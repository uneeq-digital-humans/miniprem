# CLAUDE.md

MiniPrem runs UneeQ digital humans on customer hardware (Docker) or in a customer's cloud (Kubernetes on AWS EKS or Azure AKS; GKE is in `kubernetes/terraform/gke` but not production). This repo is public: never commit credentials, real `terraform.tfvars`, or `docker/configuration.dat` (a CI check enforces this).

## Commands

```bash
# Docker install on one machine
./miniprem.sh start|stop|status|restart|logs|setup
./docker/scripts/install_miniprem.sh          # interactive first install
./setup-chatflow-post-deployment.sh           # after deployment

# Kubernetes (run from kubernetes/)
./scripts/deploy.sh                           # prompts for the cloud, checks CLI and auth, deploys
./scripts/status.sh
./scripts/scale.sh <number>
kubectl get pods -n uneeq-renderer
kubectl get nodes -L nvidia.com/gpu,uneeq.io/node-type
kubectl describe nodes -l uneeq.io/node-type=renny
```

The cloud deploy walkthrough is the `cloud-deploy` skill; GPU time-slicing and the telemetry client release are the `renny-gpu-ops` skill. Destroy and deploy scripts ask before they run (see `.claude/settings.json`).

## Things the code does not tell you

- AWS access is through SSO: run `aws sso login --profile uneeq-admin` first; `aws sts get-caller-identity` must succeed. Check VPC headroom with `kubernetes/scripts/aws/check-vpc-usage.sh` before an EKS deploy.
- Azure needs `AZURE_SUBSCRIPTION_ID` set and a GPU quota of 160 vCPUs for `Standard_NC16as_T4_v3`, requested before the first deploy.
- Rough cost per GPU node: about $1.20/hour on EKS (g5.4xlarge, A10G) and $1.50/hour on AKS (NC16as_T4_v3, T4).
- Drivers: 575+ is production tested; 580+ is required for 5xxx GPUs. Docker hosts want Ubuntu 22.04 and CUDA 12.4+. EKS uses Ubuntu AMIs because they suit Vulkan rendering.
- GPU time-slicing lives in `kubernetes/values/renny-values.yaml`: `deployment.totalReplicas` must be a multiple of `gpuTimeSlicing.replicasPerGpu`, and `deploy.sh` generates the ConfigMap from it (there is no separate time-slicing YAML).
- GPU nodes sit in private subnets, and pulling UneeQ images needs registry authentication.
- Docker monitoring: Grafana on http://localhost:3002 (3001 is the MiniPrem Monitor), Prometheus on 9090. The monitor runs in host network mode for direct Docker socket access, from a prebuilt image; its source is not in this repo.

## Telemetry

The telemetry backend is https://renny.services.uneeq.io (DynamoDB table `miniprem-telemetry`, us-east-1). The dashboard counts deployments (`deployment_id`), machines (`machine_id`, one per node) and Rennys (`installation_id`, one per pod), so two pods on one node show 1 machine and 2 Rennys.

- Logs: `kubectl logs <pod> -c telemetry -n uneeq-renderer --tail=50`
- After a pod restart its old heartbeats stay in DynamoDB; delete them by `installation_id` + timestamp.
- No data at all usually means `telemetry.enabled` is false in `renny-values.yaml` or the ConfigMap is stale.
