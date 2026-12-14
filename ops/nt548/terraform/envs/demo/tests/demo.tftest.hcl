# terraform -chdir=ops/nt548/terraform/envs/demo init -backend=false && terraform -chdir=... test
# The whole demo environment against a mocked provider: checks the contract with the deploy workflow (design §7.1)
# without an AWS account.

mock_provider "aws" {
  mock_resource "aws_apigatewayv2_api" {
    defaults = {
      api_endpoint = "https://demo.execute-api.us-east-1.amazonaws.com"
    }
  }
  mock_resource "aws_lb" {
    defaults = {
      arn        = "arn:aws:elasticloadbalancing:us-east-1:111111111111:loadbalancer/app/nt548-alb/1"
      arn_suffix = "app/nt548-alb/1"
      dns_name   = "nt548-alb-1.us-east-1.elb.amazonaws.com"
    }
  }
  mock_resource "aws_launch_template" {
    defaults = {
      id             = "lt-0123456789abcdef0"
      latest_version = 1
    }
  }
  mock_resource "aws_sns_topic" {
    defaults = {
      arn = "arn:aws:sns:us-east-1:111111111111:nt548-alarms"
    }
  }
  mock_resource "aws_cloudwatch_metric_alarm" {
    defaults = {
      arn = "arn:aws:cloudwatch:us-east-1:111111111111:alarm:nt548-x"
    }
  }
  # one mock for both parameters: the AMI id (insecure_value) and the database URL (value)
  mock_data "aws_ssm_parameter" {
    defaults = {
      insecure_value = "ami-0123456789abcdef0"
      value          = "postgresql://tg:pw@10.48.0.10:5432/tg"
    }
  }
  # what the bootstrap (#22) created
  mock_data "aws_vpc" {
    defaults = {
      id = "vpc-0123456789abcdef0"
    }
  }
  mock_data "aws_subnets" {
    defaults = {
      ids = ["subnet-0bbbbbbbbbbbbbbbb", "subnet-0aaaaaaaaaaaaaaaa"]
    }
  }
  mock_data "aws_security_group" {
    defaults = {
      id = "sg-0123456789abcdef0"
    }
  }
  mock_resource "aws_lb_target_group" {
    defaults = {
      arn        = "arn:aws:elasticloadbalancing:us-east-1:111111111111:targetgroup/nt548-tg/1"
      arn_suffix = "targetgroup/nt548-tg/1"
    }
  }
}

run "contract_outputs_exist" {
  command = apply

  assert {
    condition     = output.alb_dns_name == "nt548-alb-1.us-east-1.elb.amazonaws.com"
    error_message = "alb_dns_name is the address of the app"
  }

  assert {
    condition     = startswith(output.target_group_arn_blue, "arn:aws:elasticloadbalancing:") && startswith(output.target_group_arn_green, "arn:aws:elasticloadbalancing:")
    error_message = "target_group_arn_{blue,green} are what deploy_aws.sh polls for health"
  }

  assert {
    condition     = output.weight_blue == 100
    error_message = "a fresh environment sends everyone to blue"
  }

  assert {
    condition     = output.alb_arn_suffix == "app/nt548-alb/1" && output.target_group_arn_suffix_green == "targetgroup/nt548-tg/1"
    error_message = "the metric dimensions canary_watch.py cloudwatch needs"
  }
}

run "weight_reaches_the_listener" {
  command = apply

  variables {
    weight_blue = 10
  }

  assert {
    condition     = module.alb.weights == { blue = 10, green = 90 }
    error_message = "weight_blue of the env drives the ALB listener"
  }

  assert {
    condition     = output.weight_blue == 10
    error_message = "the live weight is echoed back for deploy_aws.sh"
  }
}

run "a_release_changes_only_the_idle_color" {
  command = apply

  variables {
    image_tag_blue     = "aaa1111"
    image_tag_green    = "bbb2222"
    data_release_green = "r-b"
    weight_blue        = 90
  }

  assert {
    condition     = output.asg_name_blue == "nt548-blue-v1" && output.asg_name_green == "nt548-green-v1"
    error_message = "asg_name_{blue,green} follow <name_prefix>-<color>-v<launch template version> (rollout = replace)"
  }

  assert {
    condition     = module.app["blue"].runs == { image_tag = "aaa1111", data_release = "r-a" }
    error_message = "blue keeps its tag and data"
  }

  assert {
    condition     = module.app["green"].runs == { image_tag = "bbb2222", data_release = "r-b" }
    error_message = "green gets its own tag and data release"
  }

  assert {
    condition = (output.image_tag_blue == "aaa1111" && output.image_tag_green == "bbb2222"
    && output.data_release_blue == "r-a" && output.data_release_green == "r-b" && output.weight_blue == 90)
    error_message = "every input of the contract is echoed back for deploy_aws.sh"
  }
}

run "fresh_environment_runs_the_placeholder" {
  command = apply

  assert {
    condition     = output.image_tag_blue == "" && output.image_tag_green == "" && module.app["blue"].runs.image_tag == "placeholder"
    error_message = "empty tags mean the placeholder; deploy_aws.sh treats that as a first deploy"
  }
}

run "monitoring_and_aiops_alarms_share_the_topic_and_the_prefix" {
  command = apply

  assert {
    condition     = length(output.alarm_names) == 17 && alltrue([for n in values(output.alarm_names) : startswith(n, "nt548-")])
    error_message = "8 fixed + 1 ALB + 2 database + 6 anomaly alarms, all found by incident.py watch --prefix nt548-"
  }

  assert {
    condition     = alltrue([for a in values(module.aiops.alarm_arns) : a != ""]) && output.sns_topic_arn == "arn:aws:sns:us-east-1:111111111111:nt548-alarms"
    error_message = "the anomaly alarms exist and notify the monitoring topic"
  }

  assert {
    condition     = module.app["green"].log_group == "/nt548/app-green" && output.log_group_names["green"] == "/nt548/app-green"
    error_message = "each color's containers log to that color's group"
  }
}

run "network_and_database_come_from_the_bootstrap" {
  command = apply

  assert {
    condition     = output.vpc_id == "vpc-0123456789abcdef0" && length(module.alb.target_group_arns) == 2
    error_message = "the ALB goes into the bootstrap's VPC"
  }

  assert {
    condition     = join(",", local.subnet_ids) == "subnet-0aaaaaaaaaaaaaaaa,subnet-0bbbbbbbbbbbbbbbb"
    error_message = "subnets are sorted, so a lookup in another order changes nothing"
  }

  assert {
    condition     = local.database_url == "postgresql://tg:pw@10.48.0.10:5432/tg" && length(data.aws_ssm_parameter.database_url) == 1
    error_message = "the real harness reads the database URL the bootstrap stored in SSM"
  }
}

run "lab_gateway_with_s3_data_and_no_model_credentials" {
  command = apply

  variables {
    gateway_https      = true
    demo_data_s3_uri   = "s3://demo-bucket/demo/releases/"
    image_tag_blue     = "aaa1111"
    image_tag_green    = "bbb2222"
    data_release_blue  = "r-one"
    data_release_green = "r-two"
  }

  assert {
    condition = (
      output.app_base_url == "https://demo.execute-api.us-east-1.amazonaws.com" &&
      alltrue([for color in ["blue", "green"] : alltrue([
        for setting in [
          "LIVE_PARAMETER=''",
          "SOURCE='s3://demo-bucket/demo/releases/'",
          "export APP_BASE_URL='${output.app_base_url}'",
        ] : strcontains(base64decode(module.app[color].user_data_base64), setting)
      ])])
    )
    error_message = "Both groups must use the API Gateway origin and the S3 release without an LLM secret."
  }
}

run "stub_needs_no_database" {
  command = plan

  variables {
    real_harness = false
  }

  assert {
    condition     = local.database_url == "" && length(data.aws_ssm_parameter.database_url) == 0
    error_message = "real_harness = false runs the harness stub, without Postgres"
  }
}

run "app_base_url_is_the_alb_unless_given" {
  command = apply

  variables {
    image_tag_blue = "aaa1111"
  }

  assert {
    condition     = strcontains(base64decode(module.app["blue"].user_data_base64), "export APP_BASE_URL='http://nt548-alb-1.us-east-1.elb.amazonaws.com'")
    error_message = "by default the origin is the ALB address"
  }
}

run "live_demo_uses_https_and_the_selected_release_on_both_colors" {
  command = apply

  variables {
    certificate_arn        = "arn:aws:acm:us-east-1:111111111111:certificate/aaaa0000-bbbb-4444-aaaa-0123456789ab"
    app_base_url           = "https://demo.example.org"
    live_runtime_parameter = "/nt548/demo/runtime"
    image_tag_blue         = "aaa1111"
    image_tag_green        = "bbb2222"
    data_release_blue      = "r-demo-blue"
    data_release_green     = "r-demo-green"
  }

  assert {
    condition = (
      output.app_base_url == var.app_base_url &&
      one(aws_vpc_security_group_ingress_rule.alb_https).from_port == 443 &&
      one(aws_vpc_security_group_ingress_rule.alb_https).to_port == 443 &&
      one(aws_vpc_security_group_ingress_rule.alb_https).security_group_id == data.aws_security_group.tier["alb"].id
    )
    error_message = "The HTTPS origin must be reachable through the ALB security group."
  }

  assert {
    condition = alltrue([for color in ["blue", "green"] : alltrue([
      for setting in [
        "LIVE_PARAMETER='/nt548/demo/runtime'",
        "export APP_BASE_URL='https://demo.example.org'",
        "data_check.py \"/data/releases/r-demo-${color}\"",
      ] : strcontains(base64decode(module.app[color].user_data_base64), setting)
    ])])
    error_message = "Both app groups must validate their own release and use the configured live runtime and HTTPS origin."
  }
}
