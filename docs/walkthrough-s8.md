# Stage S8 Walkthrough: CI/CD, Terraform, Operational Scripts & Docs

## 1. What Was Built
1. **CI/CD (`Jenkinsfile`, `docker-compose.yml` `ci` profile):**
   - Declarative pipeline running `ruff` lint/format, `pytest`, invariant gate, Docker image build/push to local `registry:2`, and `stampede-live` deployment.
2. **Infrastructure as Code (`infra/terraform/oci/` & `infra/terraform/local-docker/`):**
   - Provisions one Oracle Cloud Always Free `VM.Standard.A1.Flex` (`2` OCPUs, `12 GB` RAM), VCN, security list (public `80`/`443`, restricted `22`), and `cloud-init.yaml`.
3. **Seed, Chaos & Deployment Scripts (`scripts/`):**
   - `seed_data.py`, `chaos/kill_consumer.sh`, `chaos/flush_redis.sh`, `chaos/duplicate_messages.py`, `deploy/oracle_bootstrap.sh`, `deploy/backup_postgres.sh`.
4. **Documentation (`docs/`):**
   - `architecture.md`, `decisions.md`, `failure-modes.md`, `api-examples.md`, `results.md`.

## 2. Design Decisions & Rejected Alternatives
- **Local `registry:2` + Poll SCM Jenkins vs. Paid Cloud Registry + Public Jenkins Port:** Keeps all CI/CD inside the single free VM behind SSH tunnels without exposing port `8080` publicly.
- **Oracle Always Free Arm VM vs. Managed Cloud (RDS/ElastiCache/MSK):** Zero-cost policy compliance; all datastores run as resource-bounded Docker containers.

## 3. Failure Modes
1. **Jenkins Build Runs During Live Demo:** Mitigated by disabling concurrent builds and pausing polling jobs before demos on the 2-OCPU VM.
2. **Oracle Out-of-Capacity / VM Reclaim:** Mitigated by `nightly pg_dump` (`backup_postgres.sh`) and full git-based rebuild (`oracle_bootstrap.sh`).
3. **Unintended Public Exposure of Internal Services:** Mitigated by binding Postgres, Redis, Prometheus, Grafana, Jenkins, and Registry to `127.0.0.1` only.
