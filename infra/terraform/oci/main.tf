terraform {
  required_version = ">= 1.5.0"
  required_providers {
    oci = {
      source  = "oracle/oci"
      version = "~> 5.0"
    }
  }
}

provider "oci" {
  tenancy_ocid     = var.tenancy_ocid
  user_ocid        = var.user_ocid
  fingerprint      = var.fingerprint
  private_key_path = var.private_key_path
  region           = var.region
}

resource "oci_core_vcn" "stampede_vcn" {
  compartment_id = var.compartment_ocid
  cidr_blocks    = ["10.0.0.0/16"]
  display_name   = "stampede-vcn"
  dns_label      = "stampedevcn"
}

resource "oci_core_internet_gateway" "stampede_igw" {
  compartment_id = var.compartment_ocid
  vcn_id         = oci_core_vcn.stampede_vcn.id
  display_name   = "stampede-igw"
}

resource "oci_core_route_table" "stampede_rt" {
  compartment_id = var.compartment_ocid
  vcn_id         = oci_core_vcn.stampede_vcn.id
  display_name   = "stampede-rt"

  route_rules {
    network_entity_id = oci_core_internet_gateway.stampede_igw.id
    destination       = "0.0.0.0/0"
    destination_type  = "CIDR_BLOCK"
  }
}

resource "oci_core_security_list" "stampede_sl" {
  compartment_id = var.compartment_ocid
  vcn_id         = oci_core_vcn.stampede_vcn.id
  display_name   = "stampede-security-list"

  egress_security_rules {
    protocol    = "all"
    destination = "0.0.0.0/0"
  }

  # Public HTTP (Nginx)
  ingress_security_rules {
    protocol = "6"
    source   = "0.0.0.0/0"
    tcp_options {
      min = 80
      max = 80
    }
  }

  # Public HTTPS (Nginx)
  ingress_security_rules {
    protocol = "6"
    source   = "0.0.0.0/0"
    tcp_options {
      min = 443
      max = 443
    }
  }

  # SSH restricted to developer CIDR (Jenkins/Grafana/Prometheus reached via SSH tunnel)
  ingress_security_rules {
    protocol = "6"
    source   = var.ssh_allowed_cidr
    tcp_options {
      min = 22
      max = 22
    }
  }
}

resource "oci_core_subnet" "stampede_subnet" {
  compartment_id    = var.compartment_ocid
  vcn_id            = oci_core_vcn.stampede_vcn.id
  cidr_block        = "10.0.1.0/24"
  display_name      = "stampede-subnet"
  route_table_id    = oci_core_route_table.stampede_rt.id
  security_list_ids = [oci_core_security_list.stampede_sl.id]
}

resource "oci_core_instance" "stampede_vm" {
  availability_domain = var.availability_domain
  compartment_id      = var.compartment_ocid
  display_name        = "stampede-always-free-arm"
  shape               = "VM.Standard.A1.Flex"

  # Strictly within Oracle Always Free limits
  shape_config {
    ocpus         = 2
    memory_in_gbs = 12
  }

  source_details {
    source_type = "image"
    source_id   = var.ubuntu_arm64_image_ocid
  }

  create_vnic_details {
    subnet_id        = oci_core_subnet.stampede_subnet.id
    assign_public_ip = true
  }

  metadata = {
    ssh_authorized_keys = file(var.ssh_public_key_path)
    user_data           = base64encode(file("${path.module}/cloud-init.yaml"))
  }
}
