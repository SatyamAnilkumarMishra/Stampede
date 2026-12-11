terraform {
  required_version = ">= 1.5.0"
  required_providers {
    docker = {
      source  = "kreuzwerker/docker"
      version = "~> 3.0"
    }
  }
}

provider "docker" {}

resource "docker_network" "stampede_net" {
  name = "stampede-tf-net"
}

resource "docker_image" "redis" {
  name         = "redis:7-alpine"
  keep_locally = true
}

resource "docker_container" "redis" {
  name  = "stampede-tf-redis"
  image = docker_image.redis.image_id
  networks_advanced {
    name = docker_network.stampede_net.name
  }
  ports {
    internal = 6379
    external = 6380
    ip       = "127.0.0.1"
  }
}
