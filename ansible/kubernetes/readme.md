# 🚀 Kubernetes Cluster Deployment with Kubespray

The `kubespray` submodule pins the Kubespray version, and `kube_version` in `group_vars/all/all.yml` pins Kubernetes.

> ⚠️ This guide builds a new cluster. To upgrade the existing one, use `upgrade-cluster.yml` and go through the checklist in [INCIDENT-0](INCIDENT-0.md) first.

> ⚠️ The submodule on the main workstation has an uncommitted change in `roles/upgrade/pre-upgrade/defaults/main.yml`: `drain_fallback_enabled: true` and `drain_fallback_timeout: 180s`. If a normal drain fails during an upgrade, Kubespray then drains the node again without respecting PodDisruptionBudgets. A fresh clone does not have this change, and resetting or updating the submodule can lose it.

## 1. Requirements
- Kubernetes infrastructure has already been provisioned using [Terraform](../../tf/proxmox/main.tf) (modules `k8s_masters` and `k8s_workers`).  
  👉 Ensure the VMs are created and reachable via SSH before continuing.  

![Proxmox Infrastructure](docs/proxmox.png)

- Python 3 and Ansible are available on your workstation.  

---

## 2. Setup Environment
Create and activate a Python virtual environment, then install Kubespray dependencies:

```bash
python3 -m venv venv
source venv/bin/activate
pip install -r kubespray/requirements.txt
```

---

## 3. Setup the Cluster

### Step 1: Verify Configuration
Run a dry-run to confirm Ansible can reach the hosts and that variables are valid:

```bash
cd kubespray
ansible-playbook -i ../production.ini cluster.yml --check
```

![Ansible Dry Run](docs/ansible-during-deploying.png)

### Step 2: Deploy the Cluster
If verification passes, run the full deployment:

```bash
ansible-playbook -i ../production.ini cluster.yml -v
```

- `-v` provides verbose logs.  
- Add `-b` if privilege escalation (become) is required on your hosts.  

![Ansible Successful Deployment](docs/ansible-succesfully-deploy.png)

### Step 3: Install the NFS Client
Jellyfin, qBittorrent and Nextcloud mount NFS volumes, so every node needs `nfs-common`. Still in `kubespray/`, run this after the deployment, because it restarts kubelet:

```bash
ansible-playbook -i ../production.ini ../install-nfs-client.yaml
```

---

## 4. Configure kubectl Access

After deployment, copy the generated `super-admin.conf` kubeconfig from one of your master nodes into your local machine.  
⚠️ **Backup your existing kubeconfig** first if you already have one.

```bash
scp -i ~/Onedrive/credentials/ssh/k8s/prod/id_rsa \
  root@192.168.1.180:/etc/kubernetes/super-admin.conf \
  ~/.kube/config.yaml
```

---

## 5. Update the API Server Endpoint

By default, the kubeconfig points to the specific master node you copied it from.  
It’s recommended to update it to use the **virtual IP (VIP)** of the control plane for high availability.  

```bash
sed -i 's|server: https://[0-9\.]*:6443|server: https://192.168.1.185:6443|' ~/.kube/config.yaml
```

👉 The VIP is set by `kube_vip_address` in `group_vars/k8s_cluster/addons.yml`.  

---

## ✅ Next Steps
- Test connectivity:
  ```bash
  kubectl --kubeconfig ~/.kube/config.yaml get nodes
  ```

![kubectl get nodes](docs/kubectl_get_nodes.png)

- Merge this kubeconfig with your default `~/.kube/config` if you want to manage multiple clusters.  