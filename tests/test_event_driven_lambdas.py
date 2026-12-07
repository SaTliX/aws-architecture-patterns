"""Unit tests for the inline Lambda code of templates/hardened/event-driven.yaml.

The code is read from the template itself, so the tests always cover what is
deployed. boto3 is replaced by mocks: no AWS account is needed.
"""

import json
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

import yaml

TEMPLATE = Path(__file__).resolve().parent.parent / "templates" / "hardened" / "event-driven.yaml"


class CfnLoader(yaml.SafeLoader):
    """SafeLoader that accepts CloudFormation short tags (!Ref, !GetAtt...)."""


CfnLoader.add_multi_constructor("!", lambda loader, suffix, node: None)


def load_function(logical_id, env=None):
    template = yaml.load(TEMPLATE.read_text(encoding="utf-8"), Loader=CfnLoader)
    code = template["Resources"][logical_id]["Properties"]["Code"]["ZipFile"]

    class ClientError(Exception):
        def __init__(self, code):
            super().__init__(code)
            self.response = {"Error": {"Code": code}}

    boto3 = mock.MagicMock()
    exceptions = types.SimpleNamespace(ClientError=ClientError)
    botocore = types.SimpleNamespace(exceptions=exceptions)
    modules = {"boto3": boto3, "botocore": botocore, "botocore.exceptions": exceptions}
    namespace = {}
    with mock.patch.dict(sys.modules, modules), mock.patch.dict("os.environ", env or {}):
        exec(compile(code, logical_id, "exec"), namespace)
    return namespace, boto3, ClientError


def api_event(body):
    return {"body": json.dumps(body) if not isinstance(body, str) else body}


class OrderFunctionTests(unittest.TestCase):
    def setUp(self):
        self.ns, self.boto3, _ = load_function("OrderFunction", {"EVENT_BUS": "orders-bus"})
        self.events = self.ns["events"]
        self.events.put_events.return_value = {"FailedEntryCount": 0}

    def call(self, body):
        with mock.patch.dict("os.environ", {"EVENT_BUS": "orders-bus"}):
            return self.ns["handler"](api_event(body), None)

    def test_valid_order_is_published_to_the_custom_bus(self):
        response = self.call({"sku": "ABC-1", "quantity": 2})
        self.assertEqual(response["statusCode"], 202)
        entry = self.events.put_events.call_args.kwargs["Entries"][0]
        self.assertEqual(entry["EventBusName"], "orders-bus")
        self.assertEqual((entry["Source"], entry["DetailType"]), ("shop.orders", "OrderCreated"))
        detail = json.loads(entry["Detail"])
        self.assertEqual(detail["sku"], "ABC-1")
        self.assertEqual(len(detail["orderId"]), 36)

    def test_invalid_bodies_are_rejected_before_publishing(self):
        for body in ({"sku": "A"}, {"sku": "A", "quantity": 0}, {"sku": "A", "quantity": 101},
                     {"sku": "A", "quantity": "2"}, {"sku": "A", "quantity": 1, "price": 0}, "not json"):
            with self.subTest(body=body):
                self.assertEqual(self.call(body)["statusCode"], 400)
        self.events.put_events.assert_not_called()

    def test_publish_failure_is_reported(self):
        self.events.put_events.return_value = {"FailedEntryCount": 1}
        self.assertEqual(self.call({"sku": "A", "quantity": 1})["statusCode"], 502)


class PaymentFunctionTests(unittest.TestCase):
    def setUp(self):
        self.ns, _, self.ClientError = load_function("PaymentFunction", {"TABLE": "payments"})
        self.table = self.ns["table"]

    def test_payment_is_written_once(self):
        self.ns["handler"]({"detail": {"orderId": "o-1"}}, None)
        kwargs = self.table.put_item.call_args.kwargs
        self.assertEqual(kwargs["Item"], {"orderId": "o-1", "status": "PAID"})
        self.assertIn("attribute_not_exists", kwargs["ConditionExpression"])

    def test_duplicate_event_is_ignored(self):
        self.table.put_item.side_effect = self.ClientError("ConditionalCheckFailedException")
        self.ns["handler"]({"detail": {"orderId": "o-1"}}, None)

    def test_other_errors_are_raised_for_retry(self):
        self.table.put_item.side_effect = self.ClientError("ProvisionedThroughputExceededException")
        with self.assertRaises(self.ClientError):
            self.ns["handler"]({"detail": {"orderId": "o-1"}}, None)


class InventoryFunctionTests(unittest.TestCase):
    def setUp(self):
        self.ns, _, _ = load_function("InventoryFunction", {"TABLE": "inventory"})
        self.table = self.ns["table"]

    @staticmethod
    def record(message_id, detail):
        return {"messageId": message_id, "body": json.dumps({"detail": detail})}

    def test_only_failed_messages_are_returned(self):
        event = {"Records": [
            self.record("m1", {"sku": "A", "quantity": 1}),
            {"messageId": "m2", "body": "corrupted"},
            self.record("m3", {"sku": "B", "quantity": 3}),
        ]}
        result = self.ns["handler"](event, None)
        self.assertEqual(result, {"batchItemFailures": [{"itemIdentifier": "m2"}]})
        self.assertEqual(self.table.update_item.call_count, 2)


class NotificationFunctionTests(unittest.TestCase):
    def test_reads_order_from_sns_envelope(self):
        ns, _, _ = load_function("NotificationFunction")
        message = json.dumps({"detail": {"orderId": "o-9"}})
        with mock.patch("builtins.print") as printed:
            ns["handler"]({"Records": [{"Sns": {"Message": message}}]}, None)
        printed.assert_called_once_with(json.dumps({"notify": "o-9"}))


if __name__ == "__main__":
    unittest.main()
