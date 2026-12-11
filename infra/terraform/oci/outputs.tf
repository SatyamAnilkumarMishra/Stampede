output "vm_public_ip" {
  value       = oci_core_instance.stampede_vm.public_ip
  description = "Public IP of the Stampede Always Free Arm VM"
}

output "ssh_tunnel_hint" {
  value = "ssh -L 8080:127.0.0.1:8080 -L 3000:127.0.0.1:3000 -L 9090:127.0.0.1:9090 ubuntu@${oci_core_instance.stampede_vm.public_ip}"
}
