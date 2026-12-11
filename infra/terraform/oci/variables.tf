variable "tenancy_ocid" { type = string }
variable "user_ocid" { type = string }
variable "fingerprint" { type = string }
variable "private_key_path" { type = string }
variable "compartment_ocid" { type = string }
variable "region" {
  type    = string
  default = "us-ashburn-1"
}
variable "availability_domain" { type = string }
variable "ubuntu_arm64_image_ocid" { type = string }
variable "ssh_public_key_path" { type = string }
variable "ssh_allowed_cidr" {
  type        = string
  description = "Your laptop public IP/32 for SSH and SSH tunnels"
}
