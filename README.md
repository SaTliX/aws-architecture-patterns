# AWS Architecture Patterns

[![CI](https://github.com/SaTliX/aws-architecture-patterns/actions/workflows/ci.yml/badge.svg)](https://github.com/SaTliX/aws-architecture-patterns/actions/workflows/ci.yml)
![CloudFormation](https://img.shields.io/badge/IaC-CloudFormation-FF4F8B?logo=amazonaws&logoColor=white)
![Checkov](https://img.shields.io/badge/Checkov-0%20failed-brightgreen)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

Three classic AWS architectures — **monolith**, **microservices** and
**event-driven** — written in CloudFormation, first as I submitted them for an
AWS architecture course, then **reviewed and rebuilt** to production-grade
security standards.

| | Original | Hardened |
|---|---|---|
| Checkov failed checks | 59 | **0** (311 passed, 8 documented exceptions) |
| cfn-lint errors | 2 (one template does not deploy) | 0 |
| Functional bugs | 8, e.g. events sent to the wrong bus, load balancer without listener | fixed, Lambda code unit-tested |

The interesting part is the [design review](docs/design-review.md): 8
functional bugs and 21 security findings, most of which **no scanner reports**
(events published to the default bus, KMS keys EventBridge cannot use,
confused-deputy resource policies, non-idempotent payments).

## Architectures

### Shared network — [`network.yaml`](templates/hardened/network.yaml)

Three tiers over two Availability Zones, exported for the other stacks.

```mermaid
graph TB
    Internet((Internet)) --> IGW[Internet Gateway]
    subgraph VPC["VPC 10.0.0.0/16 · flow logs (KMS)"]
        subgraph Public["Public subnets · 10.0.1-2.0/24"]
            ALB[Application Load Balancer]
            NAT[NAT Gateway]
        end
        subgraph App["Private app subnets · 10.0.10-11.0/24"]
            EC2[EC2 Auto Scaling]
        end
        subgraph Data["Private data subnets · 10.0.20-21.0/24 · no Internet route"]
            RDS[(RDS MySQL Multi-AZ)]
        end
    end
    IGW --> ALB --> EC2 --> RDS
    EC2 -. SSM, updates .-> NAT --> IGW
```

### Monolith — [`monolith.yaml`](templates/hardened/monolith.yaml)

```mermaid
graph LR
    U[Users] -->|HTTPS TLS 1.2+| WAF[AWS WAF<br/>rate limit · common · bad inputs · SQLi]
    WAF --> ALB[ALB<br/>80 → 443 redirect]
    ALB --> ASG[Auto Scaling group<br/>2-4 × EC2 · IMDSv2 · SSM only]
    ASG -->|3306| DB[(RDS MySQL<br/>Multi-AZ · KMS · IAM auth)]
    ASG -. GetSecretValue .-> SM[Secrets Manager<br/>RDS-managed, rotated]
```

### Microservices — [`microservices.yaml`](templates/hardened/microservices.yaml)

One ALB routes by path; each service is isolated down to its own database,
secret, security groups and IAM role.

```mermaid
graph LR
    U[Users] -->|HTTPS| WAF[AWS WAF] --> ALB[ALB · path routing]
    ALB -->|/auth| A[auth ASG] --> ADB[(auth DB)]
    ALB -->|/orders| O[orders ASG] --> ODB[(orders DB)]
    ALB -->|/catalog| C[catalog ASG] --> CDB[(catalog DB)]
    ALB -->|/notifications| N[notifications ASG] --> NDB[(notifications DB)]
```

### Event-driven — [`event-driven.yaml`](templates/hardened/event-driven.yaml)

```mermaid
graph LR
    C[Signed client<br/>SigV4] -->|POST /orders| API[HTTP API<br/>IAM auth · throttling]
    API --> OF[Order λ<br/>validates input]
    OF -->|OrderCreated| BUS{{EventBridge bus<br/>+ 30-day archive}}
    BUS --> PF[Payment λ<br/>idempotent] --> PT[(Payments<br/>DynamoDB)]
    BUS --> Q[[Inventory SQS]] --> IF[Inventory λ] --> IT[(Inventory<br/>DynamoDB)]
    BUS --> T[/SNS topic/] --> NF[Notification λ]
    BUS -. failures .-> DLQ[[Dead-letter queue]]
```

Everything is encrypted with a customer managed KMS key that EventBridge is
allowed to use, every resource policy is limited to the exact rule or API with
`aws:SourceArn`, and every function has its own least-privilege role.

## Security controls at a glance

| Area | Controls |
|---|---|
| Network | 3-tier VPC, no public IP on instances, data tier without Internet route, explicit security group egress, VPC flow logs |
| Edge | HTTPS only (TLS 1.2/1.3 policy), WAF with rate limiting and managed rule sets, WAF logs with redaction, invalid header dropping |
| Identity | One IAM role per workload, scoped to its own secret, table, queue, key and log group; no SSH keys (SSM); IMDSv2 |
| Data | KMS customer managed keys with rotation, RDS-managed rotated secrets, Multi-AZ, backups, point-in-time recovery, deletion protection |
| Resilience | Auto Scaling over two AZs, SQS buffering, retries and dead-letter queues, idempotent consumers, event archive for replay |
| Observability | Encrypted log groups (1-year retention), API access logs, X-Ray tracing, RDS enhanced monitoring |

## Validate locally

```bash
pip install -r requirements-dev.txt
cfn-lint templates/hardened/*.yaml
checkov -d templates/hardened --framework cloudformation --compact
python -m unittest discover -s tests -t . -v
```

The Lambda tests read the inline code straight from the template and mock
boto3, so they run without an AWS account.

## Deploy (optional)

> These templates are validated statically but have **not been deployed**.
> Multi-AZ RDS, NAT gateway and WAF are billed: delete the stacks after use.

```bash
aws cloudformation deploy --stack-name arch-network \
  --template-file templates/hardened/network.yaml --capabilities CAPABILITY_IAM

aws cloudformation deploy --stack-name arch-monolith \
  --template-file templates/hardened/monolith.yaml --capabilities CAPABILITY_IAM \
  --parameter-overrides NetworkStack=arch-network CertificateArn=<acm-certificate-arn>

aws cloudformation deploy --stack-name arch-events \
  --template-file templates/hardened/event-driven.yaml --capabilities CAPABILITY_IAM
```

## Repository layout

```text
templates/original/   Templates as submitted for the course (do not deploy)
templates/hardened/   Reviewed templates: network, monolith, microservices, event-driven
docs/design-review.md Every finding, its impact and its fix
tests/                Unit tests for the event-driven Lambda code
```

## License

[MIT](LICENSE). The templates are my own course work; no course material is included.
