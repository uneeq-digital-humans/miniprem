---
name: cloud-deploy
description: Deploy, check, scale or tear down MiniPrem on AWS EKS, Azure AKS or GKE with the kubernetes/ scripts and terraform. Use when asked to deploy MiniPrem to a cloud, bring up a cluster, or scale Renny pods.
---

# Cloud deploy (EKS, AKS, GKE)

Run from `kubernetes/`. AWS needs an SSO session (`aws sso login --profile uneeq-admin`); Azure needs `az login` and `AZURE_SUBSCRIPTION_ID`. Destroy and deploy scripts ask before they run.

### Kubernetes Multi-Cloud Deployment
```bash
cd kubernetes/

# Multi-cloud deployment with interactive platform selection
# Supports: AWS (EKS), Azure (AKS), Google Cloud (GKE - planned)
./scripts/deploy.sh
# → Prompts for platform → validates CLI/auth → deploys infrastructure

# Platform-specific direct deployment (optional)
./scripts/deploy-aws.sh     # AWS EKS deployment (~30-45 min)
./scripts/deploy-azure.sh   # Azure AKS deployment (~35-50 min)

# Check deployment status (multi-cloud aware)
./scripts/status.sh
./scripts/scale.sh <number>
./scripts/destroy.sh
```

**Google GKE:**
```bash
cd kubernetes/terraform/gke/
cp terraform.tfvars.example terraform.tfvars
# Edit terraform.tfvars with your values
terraform init
terraform plan -out=tfplan
terraform apply tfplan  # ~15-20 min
gcloud container clusters get-credentials <cluster-name> --region <region>
```

### Kubernetes Development (Production - Multi-Cloud)

**Step 1: Choose Your Cloud Platform**
```bash
cd kubernetes/
./scripts/deploy.sh
# Interactive menu prompts for: AWS, Azure, or GCP
```

**Step 2: Platform-Specific Configuration**

**For AWS EKS:**
1. Configure AWS credentials: `aws sso login --profile <profile>` or `aws configure`
2. Edit `kubernetes/terraform/eks/terraform.tfvars`:
   - Set AWS region, VPC settings
   - Configure node group sizes
3. The script validates: AWS CLI installed, authentication active

**For Azure AKS:**
1. Configure Azure credentials: `az login`
2. Edit `kubernetes/terraform/aks/terraform.tfvars`:
   - Set Azure subscription ID, tenant ID, service principal
   - Configure resource group, VNet settings
   - Set node pool sizes
3. The script validates: Azure CLI installed, authentication active

**Step 3: Configure GPU Time-Slicing (All Platforms)**
Edit `kubernetes/values/renny-values.yaml`:
```yaml
gpuTimeSlicing:
  replicasPerGpu: 2  # Pods per GPU (2-4 recommended)
deployment:
  totalReplicas: 4   # Total pods (must be multiple of replicasPerGpu)
```

**Step 4: Deploy**
```bash
./scripts/deploy.sh
# OR use platform-specific scripts:
./scripts/deploy-aws.sh      # AWS EKS (~30-45 min)
./scripts/deploy-azure.sh    # Azure AKS (~35-50 min)
```

**Step 5: Monitor and Manage**
```bash
./scripts/status.sh    # Check deployment status (multi-cloud aware)
./scripts/scale.sh 15  # Scale Renny instances
./scripts/destroy.sh   # Complete cleanup
```
