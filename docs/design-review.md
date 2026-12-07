# Design and security review

The three templates in [`templates/original`](../templates/original) are the
CloudFormation stacks I submitted for an AWS architecture course. This review
lists what is wrong with them, from bugs that stop the stack from working to
hardening gaps, and how each point is fixed in
[`templates/hardened`](../templates/hardened).

Static analysis, run in CI on both versions:

| | cfn-lint errors | Checkov failed | Checkov passed | Documented skips |
|---|---|---|---|---|
| Original | 2 | 59 | 93 | 0 |
| Hardened | 0 | **0** | 311 | 8 |

Scanners only catch part of the problem: the most serious findings below
(**B-** = functional bugs) are invisible to Checkov and were found by reading
the templates.

## Functional bugs

| # | Template | Finding | Fix |
|---|---|---|---|
| B-1 | event-driven | **Events never reach the rule.** The order Lambda calls `put_events` without `EventBusName`, so events go to the *default* bus, while the rule listens on `OrderEventBus`. No payment, inventory or notification is ever triggered. | `EventBusName` from an environment variable; unit test asserts it. |
| B-2 | event-driven | **SNS and SQS targets fail silently.** Both are encrypted with AWS managed keys (`alias/aws/sns`, `alias/aws/sqs`), whose key policy cannot grant EventBridge `kms:GenerateDataKey`. | Customer managed key whose policy allows `events.amazonaws.com` and `sns.amazonaws.com` for this account. |
| B-3 | microservices | **The load balancer serves nothing**: no listener, no target group, the four instances are never registered. | HTTPS listener with path rules `/auth`, `/orders`, `/catalog`, `/notifications` to one target group per service. |
| B-4 | microservices | **The stack does not deploy**: security group descriptions contain apostrophes, which EC2 rejects (cfn-lint E3031). | ASCII descriptions; cfn-lint is blocking in CI. |
| B-5 | monolith, microservices | **Race between the database and its secret.** The password is resolved by secret *name* (`{{resolve:secretsmanager:MonolithDBPassword...}}`), which creates no dependency: RDS can be created before the secret exists. | `ManageMasterUserPassword: true`: RDS creates, stores and rotates its own secret. |
| B-6 | event-driven | **Inventory database unreachable and unused**: the RDS instance is created in the default VPC with its default security group, and no Lambda is attached to a VPC or uses it. | Inventory moved to DynamoDB, consumed from an SQS queue. |
| B-7 | all | **Instances without a web server or a supported AMI**: hard-coded `ami-0c02fb55956c7d316` (Amazon Linux 2, us-east-1 only) and no user data, so health checks can never pass. | AMI from the public SSM parameter for the latest Amazon Linux 2023; user data installs and starts the web server. |
| B-8 | event-driven | **Payments can be charged twice**: EventBridge delivers at least once and the payment function writes unconditionally. | Conditional write on `orderId` (idempotent); covered by a unit test. |

## Security findings

### Network and compute (monolith, microservices)

| # | Severity | Finding | Fix |
|---|---|---|---|
| S-1 | High | **Application instances in public subnets with public IPs** (`MapPublicIpOnLaunch`). Their only protection is a security group. | Three tiers: public (ALB, NAT), private app, private data with no route to the Internet. |
| S-2 | High | **HTTP only, no TLS** between users and the ALB. | HTTPS listener with ACM certificate and `ELBSecurityPolicy-TLS13-1-2-2021-06`; port 80 only redirects. |
| S-3 | High | **No isolation between microservices**: one shared app security group, one shared DB security group and one shared DB password. Any compromised service can read all four databases. | Per service: own app and DB security groups, own RDS-managed secret, own IAM role that can read only its own secret. |
| S-4 | Medium | **SSH key pair required** although SSH was removed from the security groups; no other administration path. | No key pair: SSM Session Manager through an instance role. |
| S-5 | Medium | **IMDSv1 allowed**: an SSRF in the application can steal the instance role credentials. | Launch template with `HttpTokens: required`, hop limit 1. |
| S-6 | Medium | **Unencrypted EBS volumes.** | Encrypted gp3 volumes in the launch template. |
| S-7 | Medium | **Unrestricted egress** on every security group (CloudFormation default). | Explicit egress: ALB → app on 80, app → DB on 3306 and 443 for SSM/updates; database has no egress. |
| S-8 | Medium | **Single instance, no scaling** for the monolith; single instances per microservice. | Auto Scaling groups over two AZs with target tracking on CPU, ELB health checks. |
| S-9 | Low | **No VPC flow logs.** | Flow logs to CloudWatch Logs, encrypted with a KMS key, 1-year retention. |

### Edge protection

| # | Severity | Finding | Fix |
|---|---|---|---|
| S-10 | Medium | **WAF with the common rule set only**, no rate limiting, no logging. Log4Shell and SQL injection rules missing (backend is MySQL). | Rate limit per IP, Common, Known Bad Inputs, SQLi rule sets; logging to an encrypted log group with `authorization` and `cookie` redacted. |
| S-11 | Low | **ALB accepts invalid HTTP headers** (request smuggling surface) and can be deleted by mistake. | `drop_invalid_header_fields` and deletion protection. |

### Data

| # | Severity | Finding | Fix |
|---|---|---|---|
| S-12 | Medium | **Databases without Multi-AZ, deletion protection or final snapshot.** A stack deletion destroys the data. | Multi-AZ, `DeletionProtection`, `DeletionPolicy: Snapshot`; DynamoDB tables `Retain`, deletion protection and point-in-time recovery. |
| S-13 | Low | **AWS managed keys only**, so no control over key policy or access audit; secrets not rotated. | Customer managed keys with rotation for RDS, secrets, DynamoDB, SQS, SNS, logs. |
| S-14 | Low | **No enhanced monitoring, no IAM authentication, no log export** on RDS. | Enhanced monitoring, IAM database authentication, error and slow query logs to CloudWatch. |
| S-15 | Low | **Unused S3 bucket** without public access block, versioning or logging. | Removed; an EventBridge archive provides event replay instead. |

### Event-driven application

| # | Severity | Finding | Fix |
|---|---|---|---|
| S-16 | High | **Anonymous API**: `POST /orders` has no authorization and no throttling. Anyone can create orders and run up the bill. | `AWS_IAM` authorization, stage throttling (100 req/s, burst 50), JSON access logs. |
| S-17 | High | **Confused deputy on resource policies.** The SQS and SNS policies allow `events.amazonaws.com` without a condition, and the API Gateway Lambda permission has no `SourceArn`: any EventBridge rule or API in *any* account can write to the queue or invoke the function. | `aws:SourceArn` conditions on the queue and topic policies, `SourceArn` on every Lambda permission. |
| S-18 | Medium | **No input validation**: the order function ignores the request body and publishes a hard-coded order. | Strict schema (`sku`, `quantity` 1–100, no extra fields), 400 on invalid input. |
| S-19 | Medium | **No dead-letter handling**: failed deliveries and failed invocations are lost. | DLQ on every rule target, on async Lambda invocations and as redrive target of the inventory queue; partial batch failure reporting. |
| S-20 | Low | **Shared execution role** for three functions and `AWSLambdaBasicExecutionRole` (logs on any group). | One role per function, scoped to its own log group, table, queue and key. |
| S-21 | Low | **No tracing, unlimited log retention, no concurrency limits.** | X-Ray active tracing, encrypted log groups with 1-year retention, reserved concurrency per function. |

## Documented exceptions

Every Checkov skip is written in the template next to the resource, with its reason:

| Check | Resource | Reason |
|---|---|---|
| `CKV_AWS_260` | ALB security groups | Port 80 is open only to redirect to HTTPS. |
| `CKV_AWS_91` | Load balancers | Access logs need a region-specific bucket policy; WAF logs record requests in this lab. |
| `CKV2_AWS_12` | VPC | The default security group cannot be emptied from CloudFormation; nothing uses it. |
| `CKV_AWS_117` | Lambda functions | They only call AWS APIs: a VPC would only add a NAT dependency. |

## Limits

- The hardened templates are validated statically (cfn-lint, Checkov, unit
  tests). **They have not been deployed** to an AWS account.
- A single NAT gateway keeps the lab cheap; production would use one per AZ.
- Costs: Multi-AZ RDS (one per microservice), NAT gateway and WAF are not
  free-tier. Delete the stacks after testing (database deletion protection must
  be disabled first).
