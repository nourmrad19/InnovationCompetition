# AquaLeak on Huawei Cloud - minimal, free-tier-friendly stack.
#   terraform init && terraform plan -var="district=sousse-d1" -out=plan.tfplan && terraform apply plan.tfplan
# Credentials: export HW_ACCESS_KEY / HW_SECRET_KEY (never commit them).
# Flavors differ per region: list them with
#   hcloud RDS ListFlavors --database_name=PostgreSQL --version_name=14 --cli-region=<region>
#   hcloud ECS ListFlavors --cli-region=<region>
# and pick the ones marked as free trial on https://activity.huaweicloud.com/intl/en-us/free_packages/
# Always review `terraform plan` before applying: these are pay-per-use resources once a free quota ends.

terraform {
  required_providers {
    huaweicloud = { source = "huaweicloud/huaweicloud", version = ">= 1.60.0" }
  }
}

provider "huaweicloud" { region = var.region }

variable "region" { default = "ap-southeast-1" }
variable "district" { default = "d1" }
variable "db_password" { sensitive = true }
variable "redis_password" { sensitive = true }
variable "rds_flavor" { default = "rds.pg.n1.large.2" }       # replace with a free-trial flavor
variable "ecs_flavor" { default = "s6.small.1" }              # 1 vCPU / 1-2 GiB
variable "dcs_flavor" { default = "redis.single.xu1.tiny.128" } # 128 MB single node

data "huaweicloud_availability_zones" "az" {}
data "huaweicloud_images_image" "ubuntu" {
  name        = "Ubuntu 22.04 server 64bit"
  most_recent = true
}

resource "huaweicloud_vpc" "vpc" {
  name = "aqualeak-${var.district}"
  cidr = "10.10.0.0/16"
}

resource "huaweicloud_vpc_subnet" "subnet" {
  name       = "aqualeak-${var.district}"
  cidr       = "10.10.1.0/24"
  gateway_ip = "10.10.1.1"
  vpc_id     = huaweicloud_vpc.vpc.id
}

resource "huaweicloud_networking_secgroup" "sg" { name = "aqualeak-${var.district}" }

resource "huaweicloud_networking_secgroup_rule" "api" {
  security_group_id = huaweicloud_networking_secgroup.sg.id
  direction         = "ingress"
  ethertype         = "IPv4"
  protocol          = "tcp"
  port_range_min    = 8000
  port_range_max    = 8000
  remote_ip_prefix  = "0.0.0.0/0" # restrict to IoTDA + your office IPs in production
}

resource "huaweicloud_networking_secgroup_rule" "internal" {
  security_group_id = huaweicloud_networking_secgroup.sg.id
  direction         = "ingress"
  ethertype         = "IPv4"
  remote_ip_prefix  = "10.10.0.0/16"
}

# RDS for PostgreSQL: alerts, work orders, reading history
resource "huaweicloud_rds_instance" "db" {
  name              = "aqualeak-${var.district}"
  flavor            = var.rds_flavor
  vpc_id            = huaweicloud_vpc.vpc.id
  subnet_id         = huaweicloud_vpc_subnet.subnet.id
  security_group_id = huaweicloud_networking_secgroup.sg.id
  availability_zone = [data.huaweicloud_availability_zones.az.names[0]]
  db {
    type     = "PostgreSQL"
    version  = "14"
    password = var.db_password
  }
  volume {
    type = "CLOUDSSD"
    size = 40
  }
}

# DCS for Redis: latest values for the dashboard, IoT frame assembly
resource "huaweicloud_dcs_instance" "cache" {
  name               = "aqualeak-${var.district}"
  engine             = "Redis"
  engine_version     = "6.0"
  capacity           = 0.125
  flavor             = var.dcs_flavor
  availability_zones = [data.huaweicloud_availability_zones.az.names[0]]
  password           = var.redis_password
  vpc_id             = huaweicloud_vpc.vpc.id
  subnet_id          = huaweicloud_vpc_subnet.subnet.id
}

# SMN topic: SMS / e-mail alerts to the on-call team (add subscriptions in the console)
resource "huaweicloud_smn_topic" "alerts" {
  name         = "aqualeak-${var.district}-alerts"
  display_name = "AquaLeak"
}

# ECS: runs the API + dashboard container
resource "huaweicloud_compute_instance" "api" {
  name               = "aqualeak-${var.district}-api"
  image_id           = data.huaweicloud_images_image.ubuntu.id
  flavor_id          = var.ecs_flavor
  security_group_ids = [huaweicloud_networking_secgroup.sg.id]
  availability_zone  = data.huaweicloud_availability_zones.az.names[0]
  user_data          = file("${path.module}/cloud-init.sh")
  network { uuid = huaweicloud_vpc_subnet.subnet.id }
}

resource "huaweicloud_vpc_eip" "api" {
  publicip { type = "5_bgp" }
  bandwidth {
    name        = "aqualeak-${var.district}"
    size        = 2
    share_type  = "PER"
    charge_mode = "traffic"
  }
}

resource "huaweicloud_compute_eip_associate" "api" {
  public_ip   = huaweicloud_vpc_eip.api.address
  instance_id = huaweicloud_compute_instance.api.id
}

output "api_url" { value = "http://${huaweicloud_vpc_eip.api.address}:8000" }
output "database_url" {
  value     = "postgresql+psycopg2://root:${var.db_password}@${huaweicloud_rds_instance.db.fixed_ip}:5432/postgres"
  sensitive = true
}
output "redis_url" {
  value     = "redis://:${var.redis_password}@${huaweicloud_dcs_instance.cache.private_ip}:6379/0"
  sensitive = true
}
output "smn_topic_urn" { value = huaweicloud_smn_topic.alerts.topic_urn }
