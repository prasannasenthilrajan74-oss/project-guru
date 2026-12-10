# BankIntel AWS Infrastructure as Code (Terraform)
# Region: AWS India (ap-south-1) for application, RDS PostgreSQL, and S3 storage.

terraform {
  required_version = ">= 1.6.0"
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 5.0"
    }
  }
}

variable "environment" {
  type    = string
  default = "prod"
}

variable "aws_region" {
  type    = string
  default = "ap-south-1"
}

variable "monthly_budget_inr" {
  type    = number
  default = 150000
}

variable "waf_allowed_countries" {
  description = "Optional list of ISO 3166-1 alpha-2 country codes allowed through WAF (empty disables geo-blocking)"
  type        = list(string)
  default     = []
}

variable "alb_arn" {
  description = "Optional Application Load Balancer ARN to associate with aws_wafv2_web_acl.api_waf"
  type        = string
  default     = ""
}

provider "aws" {
  region = var.aws_region
  default_tags {
    tags = {
      Project     = "BankIntel"
      Environment = var.environment
      ManagedBy   = "Terraform"
    }
  }
}

# --- VPC & Private Subnets ---
resource "aws_vpc" "main" {
  cidr_block           = "10.20.0.0/16"
  enable_dns_support   = true
  enable_dns_hostnames = true
  tags = { Name = "bankintel-${var.environment}-vpc" }
}

resource "aws_subnet" "private_a" {
  vpc_id            = aws_vpc.main.id
  cidr_block        = "10.20.1.0/24"
  availability_zone = "${var.aws_region}a"
  tags = { Name = "bankintel-${var.environment}-private-a" }
}

resource "aws_subnet" "private_b" {
  vpc_id            = aws_vpc.main.id
  cidr_block        = "10.20.2.0/24"
  availability_zone = "${var.aws_region}b"
  tags = { Name = "bankintel-${var.environment}-private-b" }
}

# --- KMS Keys (Separate keys for Active vs Archive storage) ---
resource "aws_kms_key" "active_s3" {
  description             = "KMS key for BankIntel active customer documents"
  enable_key_rotation     = true
  deletion_window_in_days = 30
}

resource "aws_kms_key" "archive_s3" {
  description             = "Dedicated KMS key for BankIntel 1-year archive vault"
  enable_key_rotation     = true
  deletion_window_in_days = 30
}

resource "aws_kms_key" "data" {
  description             = "KMS key for BankIntel RDS PostgreSQL and Secrets Manager"
  enable_key_rotation     = true
  deletion_window_in_days = 30
}

# --- Private S3 Active & Archive Buckets ---
resource "aws_s3_bucket" "active" {
  bucket = "bankintel-${var.environment}-active-${var.aws_region}"
}

resource "aws_s3_bucket_public_access_block" "active" {
  bucket                  = aws_s3_bucket.active.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_server_side_encryption_configuration" "active" {
  bucket = aws_s3_bucket.active.id
  rule {
    apply_server_side_encryption_by_default {
      kms_master_key_id = aws_kms_key.active_s3.arn
      sse_algorithm     = "aws:kms"
    }
  }
}

resource "aws_s3_bucket_policy" "active_ssl_only" {
  bucket = aws_s3_bucket.active.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid       = "DenyInsecureTransport"
        Effect    = "Deny"
        Principal = "*"
        Action    = "s3:*"
        Resource = [
          aws_s3_bucket.active.arn,
          "${aws_s3_bucket.active.arn}/*"
        ]
        Condition = {
          Bool = {
            "aws:SecureTransport" = "false"
          }
        }
      }
    ]
  })
}

resource "aws_s3_bucket" "archive" {
  bucket = "bankintel-${var.environment}-archive-${var.aws_region}"
}

resource "aws_s3_bucket_public_access_block" "archive" {
  bucket                  = aws_s3_bucket.archive.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_server_side_encryption_configuration" "archive" {
  bucket = aws_s3_bucket.archive.id
  rule {
    apply_server_side_encryption_by_default {
      kms_master_key_id = aws_kms_key.archive_s3.arn
      sse_algorithm     = "aws:kms"
    }
  }
}

resource "aws_s3_bucket_versioning" "archive" {
  bucket = aws_s3_bucket.archive.id
  versioning_configuration {
    status = "Enabled"
  }
}

resource "aws_s3_bucket_policy" "archive_ssl_only" {
  bucket = aws_s3_bucket.archive.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid       = "DenyInsecureTransport"
        Effect    = "Deny"
        Principal = "*"
        Action    = "s3:*"
        Resource = [
          aws_s3_bucket.archive.arn,
          "${aws_s3_bucket.archive.arn}/*"
        ]
        Condition = {
          Bool = {
            "aws:SecureTransport" = "false"
          }
        }
      }
    ]
  })
}

# 1-Year Retention then automatic permanent erasure
resource "aws_s3_bucket_lifecycle_configuration" "archive_retention" {
  bucket = aws_s3_bucket.archive.id
  rule {
    id     = "expire-after-365-days"
    status = "Enabled"
    expiration {
      days = 365
    }
    noncurrent_version_expiration {
      noncurrent_days = 30
    }
  }
}

# --- SQS Queues with Dead-Letter Queue ---
resource "aws_sqs_queue" "ocr_dlq" {
  name                      = "bankintel-${var.environment}-ocr-dlq"
  message_retention_seconds = 1209600
  kms_master_key_id         = "alias/aws/sqs"
}

resource "aws_sqs_queue" "ocr_jobs" {
  name                       = "bankintel-${var.environment}-ocr-jobs"
  visibility_timeout_seconds = 180
  kms_master_key_id          = "alias/aws/sqs"
  redrive_policy = jsonencode({
    deadLetterTargetArn = aws_sqs_queue.ocr_dlq.arn
    maxReceiveCount     = 3
  })
}

# --- Secrets Manager (Gemini & Razorpay keys) ---
resource "aws_secretsmanager_secret" "integrations" {
  name                    = "bankintel/${var.environment}/integrations"
  kms_key_id              = aws_kms_key.data.arn
  recovery_window_in_days = 30
}

# --- RDS PostgreSQL (KMS Encrypted + SSL Enforced) ---
resource "aws_db_subnet_group" "main" {
  name       = "bankintel-${var.environment}-db-subnets"
  subnet_ids = [aws_subnet.private_a.id, aws_subnet.private_b.id]
  tags       = { Name = "bankintel-${var.environment}-db-subnets" }
}

resource "aws_security_group" "rds" {
  name        = "bankintel-${var.environment}-rds-sg"
  description = "Restrict PostgreSQL access to private VPC CIDR"
  vpc_id      = aws_vpc.main.id

  ingress {
    description = "PostgreSQL TLS from VPC"
    from_port   = 5432
    to_port     = 5432
    protocol    = "tcp"
    cidr_blocks = [aws_vpc.main.cidr_block]
  }

  egress {
    description = "No outbound traffic from RDS"
    from_port   = 0
    to_port     = 0
    protocol    = "-1"
    cidr_blocks = []
  }
}

resource "aws_db_parameter_group" "postgres_ssl" {
  name   = "bankintel-${var.environment}-pg16-ssl"
  family = "postgres16"

  parameter {
    name  = "rds.force_ssl"
    value = "1"
  }
}

resource "aws_db_instance" "postgres" {
  identifier                    = "bankintel-${var.environment}-pg"
  engine                        = "postgres"
  engine_version                = "16.4"
  instance_class                = "db.t4g.medium"
  allocated_storage             = 50
  max_allocated_storage         = 200
  db_name                       = "bankintel"
  username                      = "bankintel_admin"
  manage_master_user_password   = true
  master_user_secret_kms_key_id = aws_kms_key.data.arn
  storage_encrypted             = true
  kms_key_id                    = aws_kms_key.data.arn
  db_subnet_group_name          = aws_db_subnet_group.main.name
  vpc_security_group_ids        = [aws_security_group.rds.id]
  parameter_group_name          = aws_db_parameter_group.postgres_ssl.name
  publicly_accessible           = false
  multi_az                      = var.environment == "prod"
  backup_retention_period       = 7
  deletion_protection           = var.environment == "prod"
  skip_final_snapshot           = var.environment != "prod"
  final_snapshot_identifier     = var.environment == "prod" ? "bankintel-${var.environment}-final" : null
}

# --- Cognito User Pool ---
resource "aws_cognito_user_pool" "users" {
  name = "bankintel-${var.environment}-users"
  mfa_configuration = "OPTIONAL"
  software_token_mfa_configuration {
    enabled = true
  }
  password_policy {
    minimum_length    = 12
    require_lowercase = true
    require_numbers   = true
    require_symbols   = true
    require_uppercase = true
  }
}

# --- ECS Cluster & CloudWatch Audit Log Group ---
resource "aws_ecs_cluster" "main" {
  name = "bankintel-${var.environment}-cluster"
  setting {
    name  = "containerInsights"
    value = "enabled"
  }
}

resource "aws_cloudwatch_log_group" "audit" {
  name              = "/bankintel/${var.environment}/audit"
  retention_in_days = 365
}

# --- WAF Web ACL ---
resource "aws_wafv2_web_acl" "api_waf" {
  name        = "bankintel-${var.environment}-waf"
  scope       = "REGIONAL"
  description = "Edge L7 managed protection, SQLi/XSS defense, and rate limiting for BankIntel API"

  default_action {
    allow {}
  }

  rule {
    name     = "AWSManagedRulesAmazonIpReputationList"
    priority = 1
    override_action {
      none {}
    }
    statement {
      managed_rule_group_statement {
        name        = "AWSManagedRulesAmazonIpReputationList"
        vendor_name = "AWS"
      }
    }
    visibility_config {
      cloudwatch_metrics_enabled = true
      metric_name                = "AWSManagedRulesAmazonIpReputationList"
      sampled_requests_enabled   = true
    }
  }

  # Override SizeRestrictions_BODY to count so 25MB PDF uploads to /local/statements/upload
  # (and large analysis payloads) are not rejected by the default 8KB CRS body inspection cap.
  # Non-upload endpoints are constrained separately via scoped ByteMatch in rule priority 7.
  rule {
    name     = "AWSManagedRulesCommonRuleSet"
    priority = 2
    override_action {
      none {}
    }
    statement {
      managed_rule_group_statement {
        name        = "AWSManagedRulesCommonRuleSet"
        vendor_name = "AWS"

        rule_action_override {
          name = "SizeRestrictions_BODY"
          action_to_use {
            count {}
          }
        }
      }
    }
    visibility_config {
      cloudwatch_metrics_enabled = true
      metric_name                = "AWSManagedRulesCommonRuleSet"
      sampled_requests_enabled   = true
    }
  }

  rule {
    name     = "AWSManagedRulesKnownBadInputsRuleSet"
    priority = 3
    override_action {
      none {}
    }
    statement {
      managed_rule_group_statement {
        name        = "AWSManagedRulesKnownBadInputsRuleSet"
        vendor_name = "AWS"
      }
    }
    visibility_config {
      cloudwatch_metrics_enabled = true
      metric_name                = "AWSManagedRulesKnownBadInputsRuleSet"
      sampled_requests_enabled   = true
    }
  }

  rule {
    name     = "AWSManagedRulesSQLiRuleSet"
    priority = 4
    override_action {
      none {}
    }
    statement {
      managed_rule_group_statement {
        name        = "AWSManagedRulesSQLiRuleSet"
        vendor_name = "AWS"
      }
    }
    visibility_config {
      cloudwatch_metrics_enabled = true
      metric_name                = "AWSManagedRulesSQLiRuleSet"
      sampled_requests_enabled   = true
    }
  }

  rule {
    name     = "RateLimitLoginAndEnquiry"
    priority = 5
    action {
      block {}
    }
    statement {
      rate_based_statement {
        limit              = 100
        aggregate_key_type = "IP"

        scope_down_statement {
          or_statement {
            statement {
              byte_match_statement {
                positional_constraint = "STARTS_WITH"
                search_string         = "/local/login"
                field_to_match {
                  uri_path {}
                }
                text_transformation {
                  priority = 0
                  type     = "LOWERCASE"
                }
              }
            }
            statement {
              byte_match_statement {
                positional_constraint = "STARTS_WITH"
                search_string         = "/local/enquiry"
                field_to_match {
                  uri_path {}
                }
                text_transformation {
                  priority = 0
                  type     = "LOWERCASE"
                }
              }
            }
            statement {
              byte_match_statement {
                positional_constraint = "STARTS_WITH"
                search_string         = "/local/license/activate"
                field_to_match {
                  uri_path {}
                }
                text_transformation {
                  priority = 0
                  type     = "LOWERCASE"
                }
              }
            }
          }
        }
      }
    }
    visibility_config {
      cloudwatch_metrics_enabled = true
      metric_name                = "RateLimitLoginAndEnquiry"
      sampled_requests_enabled   = true
    }
  }

  rule {
    name     = "RateLimitPerIP"
    priority = 6
    action {
      block {}
    }
    statement {
      rate_based_statement {
        limit              = 1000
        aggregate_key_type = "IP"
      }
    }
    visibility_config {
      cloudwatch_metrics_enabled = true
      metric_name                = "RateLimitPerIP"
      sampled_requests_enabled   = true
    }
  }

  # Enforce body size limit on standard endpoints while exempting 25MB PDF uploads
  # (/local/statements/upload, /extract) and statement analysis/report JSON endpoints.
  rule {
    name     = "EnforceBodySizeOutsidePdfUpload"
    priority = 7
    action {
      block {}
    }
    statement {
      and_statement {
        statement {
          not_statement {
            statement {
              or_statement {
                statement {
                  byte_match_statement {
                    positional_constraint = "STARTS_WITH"
                    search_string         = "/local/statements/upload"
                    field_to_match {
                      uri_path {}
                    }
                    text_transformation {
                      priority = 0
                      type     = "LOWERCASE"
                    }
                  }
                }
                statement {
                  byte_match_statement {
                    positional_constraint = "STARTS_WITH"
                    search_string         = "/extract"
                    field_to_match {
                      uri_path {}
                    }
                    text_transformation {
                      priority = 0
                      type     = "LOWERCASE"
                    }
                  }
                }
                statement {
                  byte_match_statement {
                    positional_constraint = "STARTS_WITH"
                    search_string         = "/analyze"
                    field_to_match {
                      uri_path {}
                    }
                    text_transformation {
                      priority = 0
                      type     = "LOWERCASE"
                    }
                  }
                }
                statement {
                  byte_match_statement {
                    positional_constraint = "STARTS_WITH"
                    search_string         = "/report"
                    field_to_match {
                      uri_path {}
                    }
                    text_transformation {
                      priority = 0
                      type     = "LOWERCASE"
                    }
                  }
                }
                statement {
                  byte_match_statement {
                    positional_constraint = "STARTS_WITH"
                    search_string         = "/local/analyses"
                    field_to_match {
                      uri_path {}
                    }
                    text_transformation {
                      priority = 0
                      type     = "LOWERCASE"
                    }
                  }
                }
                statement {
                  byte_match_statement {
                    positional_constraint = "ENDS_WITH"
                    search_string         = "/transactions"
                    field_to_match {
                      uri_path {}
                    }
                    text_transformation {
                      priority = 0
                      type     = "LOWERCASE"
                    }
                  }
                }
              }
            }
          }
        }
        statement {
          size_constraint_statement {
            comparison_operator = "GT"
            size                = 65536
            field_to_match {
              body {
                oversize_handling = "MATCH"
              }
            }
            text_transformation {
              priority = 0
              type     = "NONE"
            }
          }
        }
      }
    }
    visibility_config {
      cloudwatch_metrics_enabled = true
      metric_name                = "EnforceBodySizeOutsidePdfUpload"
      sampled_requests_enabled   = true
    }
  }

  dynamic "rule" {
    for_each = length(var.waf_allowed_countries) > 0 ? [1] : []
    content {
      name     = "GeoAllowList"
      priority = 8
      action {
        block {}
      }
      statement {
        not_statement {
          statement {
            geo_match_statement {
              country_codes = var.waf_allowed_countries
            }
          }
        }
      }
      visibility_config {
        cloudwatch_metrics_enabled = true
        metric_name                = "GeoAllowList"
        sampled_requests_enabled   = true
      }
    }
  }

  visibility_config {
    cloudwatch_metrics_enabled = true
    metric_name                = "bankintel-waf"
    sampled_requests_enabled   = true
  }
}

# AWS WAFv2 requires CloudWatch log group names to begin with "aws-waf-logs-".
resource "aws_cloudwatch_log_group" "waf_logs" {
  name              = "aws-waf-logs-bankintel-${var.environment}"
  retention_in_days = 365
}

resource "aws_wafv2_web_acl_logging_configuration" "api_waf" {
  log_destination_configs = [aws_cloudwatch_log_group.waf_logs.arn]
  resource_arn            = aws_wafv2_web_acl.api_waf.arn

  redacted_fields {
    single_header {
      name = "authorization"
    }
  }
  redacted_fields {
    single_header {
      name = "cookie"
    }
  }
}

resource "aws_cloudwatch_metric_alarm" "waf_high_blocked_requests" {
  alarm_name          = "bankintel-${var.environment}-waf-high-blocked-requests"
  comparison_operator = "GreaterThanThreshold"
  evaluation_periods  = 2
  metric_name         = "BlockedRequests"
  namespace           = "AWS/WAFV2"
  period              = 300
  statistic           = "Sum"
  threshold           = 100
  alarm_description   = "Triggers when BankIntel WAF blocks an unusually high number of requests"
  treat_missing_data  = "notBreaching"

  dimensions = {
    WebACL = aws_wafv2_web_acl.api_waf.name
    Region = var.aws_region
    Rule   = "ALL"
  }
}

resource "aws_wafv2_web_acl_association" "alb" {
  count        = var.alb_arn != "" ? 1 : 0
  resource_arn = var.alb_arn
  web_acl_arn  = aws_wafv2_web_acl.api_waf.arn
}
