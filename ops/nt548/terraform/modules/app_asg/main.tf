# One color of the app (#25): launch template + auto scaling group + CPU target tracking, attached to the color's
# target group. Called twice (blue, green) by envs/demo. Changing image_tag or data_release changes the user-data,
# hence a new launch template version. How the instances move to it depends on var.rollout:
#
# - "replace" (Learner Lab): the group is named after the launch template version and is create_before_destroy, so a
#   new version makes a new group; `terraform apply` waits until its targets are healthy (wait_for_elb_capacity),
#   then deletes the old group, whose instances drain from the target group. Learner Lab's SCP denies
#   autoscaling:StartInstanceRefresh (AWS-14, #81), so this is the only way there. apply returns once the new
#   version serves.
# - "refresh": one group named <prefix>-<color>; the instance refresh replaces the instances, launch first, then
#   terminate (min 100 % / max 200 % healthy). The refresh runs after `terraform apply` returns, so whoever waits for
#   the new version (ops/nt548/deploy_aws.sh, #29) waits for the refresh to finish, not only for healthy targets.
#
# Either way a color with one instance never drops to zero.

terraform {
  required_version = ">= 1.5"
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = ">= 5.30"
    }
  }
}

data "aws_ssm_parameter" "al2023" {
  count = var.ami_id == "" ? 1 : 0
  name  = "/aws/service/ami-amazon-linux-latest/al2023-ami-kernel-default-x86_64"
}

locals {
  name               = "${var.name_prefix}-${var.color}"
  asg_name           = var.rollout == "replace" ? "${local.name}-v${aws_launch_template.app.latest_version}" : local.name
  ami_id             = var.ami_id != "" ? var.ami_id : data.aws_ssm_parameter.al2023[0].insecure_value
  repo_ref           = var.repo_ref != "" ? var.repo_ref : (var.image_tag != "" ? var.image_tag : "main")
  bundled_data       = var.live_runtime_parameter != "" || var.demo_data_s3_uri != ""
  user_data_template = local.bundled_data ? "user_data_live.sh.tftpl" : "user_data.sh.tftpl"
  # replace(): a Windows checkout without .gitattributes renders CRLF, the runner LF; the same release must give the
  # same launch template, or a deploy from the runner rebuilds both colors (29/11).
  user_data = replace(templatefile("${path.module}/${local.user_data_template}", {
    color                  = var.color
    image_tag              = var.image_tag
    data_release           = var.data_release
    database_url           = var.database_url
    app_base_url           = var.app_base_url
    registry               = var.registry
    repo_url               = var.repo_url
    repo_ref               = local.repo_ref
    log_group              = var.log_group
    region                 = var.region
    live_runtime_parameter = var.live_runtime_parameter
    demo_data_s3_uri       = var.demo_data_s3_uri
    runtime_script         = base64gzip(replace(file("${path.module}/../../../live_runtime.py"), "\r", ""))
    live_compose           = base64gzip(replace(file("${path.module}/../../../compose/app.live.yml"), "\r", ""))
  }), "\r", "")
  tags = merge(var.tags, {
    project      = "nt548"
    color        = var.color
    image_tag    = var.image_tag != "" ? var.image_tag : "placeholder"
    data_release = var.data_release
  })
}

resource "aws_launch_template" "app" {
  name_prefix            = "${local.name}-"
  image_id               = local.ami_id
  instance_type          = var.instance_type
  vpc_security_group_ids = var.security_group_ids
  user_data              = base64encode(local.user_data)
  update_default_version = true

  iam_instance_profile {
    name = var.instance_profile_name
  }

  metadata_options {
    http_tokens   = "required" # IMDSv2 only
    http_endpoint = "enabled"
  }

  monitoring {
    enabled = var.detailed_monitoring # 1-minute CPU, so target tracking reacts within minutes
  }

  tag_specifications {
    resource_type = "instance"
    tags          = merge(local.tags, { Name = local.name })
  }

  tags = local.tags

  lifecycle {
    precondition {
      condition     = !local.bundled_data || can(regex("^https://[a-zA-Z0-9.-]+(:[0-9]+)?$", var.app_base_url))
      error_message = "The live demo requires an HTTPS app_base_url for browser journey operations."
    }
    precondition {
      condition     = var.live_runtime_parameter == "" || var.demo_data_s3_uri == ""
      error_message = "Select either SSM runtime or simulated model with S3, never both."
    }
  }
}

resource "aws_autoscaling_group" "app" {
  name                      = local.asg_name
  min_size                  = var.min_size
  max_size                  = var.max_size
  vpc_zone_identifier       = var.subnet_ids
  target_group_arns         = var.target_group_arns
  health_check_type         = length(var.target_group_arns) > 0 ? "ELB" : "EC2"
  health_check_grace_period = var.warmup_seconds
  default_instance_warmup   = var.warmup_seconds
  wait_for_elb_capacity     = length(var.target_group_arns) > 0 ? var.min_size : null # create waits for healthy targets
  enabled_metrics           = ["GroupDesiredCapacity", "GroupInServiceInstances", "GroupTotalInstances"]

  launch_template {
    id      = aws_launch_template.app.id
    version = aws_launch_template.app.latest_version
  }

  dynamic "instance_refresh" {
    for_each = var.rollout == "refresh" ? [1] : []
    content {
      strategy = "Rolling"
      preferences {
        min_healthy_percentage = 100 # launch the new instance before the old one goes
        max_healthy_percentage = 200
        instance_warmup        = var.warmup_seconds
      }
    }
  }

  dynamic "tag" {
    for_each = merge(local.tags, { Name = local.name })
    content {
      key                 = tag.key
      value               = tag.value
      propagate_at_launch = true
    }
  }

  lifecycle {
    ignore_changes        = [desired_capacity] # target tracking owns it; an apply must not undo a scale-out
    create_before_destroy = true               # rollout = "replace": the new group serves before the old one goes
  }
}

resource "aws_autoscaling_policy" "cpu" {
  name                   = "${local.name}-cpu-${var.cpu_target}"
  autoscaling_group_name = aws_autoscaling_group.app.name
  policy_type            = "TargetTrackingScaling"

  target_tracking_configuration {
    predefined_metric_specification {
      predefined_metric_type = "ASGAverageCPUUtilization"
    }
    target_value = var.cpu_target
  }
}
