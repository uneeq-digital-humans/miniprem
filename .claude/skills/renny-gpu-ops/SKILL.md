---
name: renny-gpu-ops
description: Change GPU time-slicing on a running MiniPrem cluster, or release a new version of the Renny telemetry client script to a cluster.
---

# Renny GPU operations

**Changing GPU Time-Slicing After Deployment:**
```bash
# Edit kubernetes/values/renny-values.yaml, then:
cd kubernetes/
./scripts/deploy.sh  # Automatically updates ConfigMap and restarts GPU device plugins

# OR manually update:
kubectl apply -f - <<EOF
apiVersion: v1
kind: ConfigMap
metadata:
  name: renny-time-slicing-config
  namespace: gpu-operator
data:
  renny: |-
    version: v1
    flags:
      migStrategy: none
    sharing:
      timeSlicing:
        resources:
        - name: nvidia.com/gpu
          replicas: 4  # Match gpuTimeSlicing.replicasPerGpu
EOF
kubectl delete pods -n gpu-operator -l app=nvidia-device-plugin-daemonset
```

## Releasing the telemetry client script

```bash
# 1. Edit the script
vim kubernetes/renny/scripts/renny-telemetry-client.sh

# 2. Update ConfigMap in cluster
kubectl create configmap renny-telemetry -n uneeq-renderer \
  --from-file=telemetry-client.sh=renny/scripts/renny-telemetry-client.sh \
  --dry-run=client -o yaml | kubectl apply -f -

# 3. Restart pods to apply changes
kubectl delete pods --all -n uneeq-renderer
```
