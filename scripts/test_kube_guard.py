import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

HOOK = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".claude/hooks/kube_guard.py")


def kubeconfig(current):
    clusters = {"lab": "https://192.168.1.185:6443", "work": "https://203.0.113.9:6443"}
    return json.dumps({
        "apiVersion": "v1", "kind": "Config", "current-context": current, "users": [{"name": "u", "user": {}}],
        "clusters": [{"name": n, "cluster": {"server": s}} for n, s in clusters.items()],
        "contexts": [{"name": n, "context": {"cluster": n, "user": "u"}} for n in clusters]})


class KubeGuard(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        cls.dir = cls.temp.name
        files = {
            "lab.conf": kubeconfig("lab"), "work.conf": kubeconfig("work"), "none.conf": kubeconfig(""),
            "ok.sh": "#!/bin/bash\nkubectl get ns\n", "bad.sh": "#!/bin/bash\nkubectl --context work get ns\n",
            "odd.sh": "#!/bin/bash\n[[ a =~ ^( ]]\nkubectl get ns\n",
            "app.py": "#!/usr/bin/env python3\nrun(['kubectl', '--context', 'work', 'get', 'ns'])\n",
        }
        for name, content in files.items():
            with open(os.path.join(cls.dir, name), "w", encoding="utf-8") as file:
                file.write(content)

    @classmethod
    def tearDownClass(cls):
        cls.temp.cleanup()

    def blocked(self, command, current="lab"):
        env = {**os.environ, "KUBECONFIG": os.path.join(self.dir, current + ".conf")}
        result = subprocess.run([sys.executable, HOOK], input=json.dumps(
            {"tool_input": {"command": command}, "cwd": self.dir}),
            env=env, capture_output=True, text=True, check=False)
        self.assertIn(result.returncode, (0, 2), result.stderr)
        return result.returncode == 2

    def test_allowed_on_the_home_lab(self):
        for command in (
            "kubectl get pods -A", "kubectl -n x exec p -- curl --server=https://other -s http://x",
            "kubectl --context lab get ns", "kubectl config use-context lab && kubectl get ns",
            "helm upgrade --install a b --kube-context=lab", "KUBECONFIG=./lab.conf kubectl get ns",
            "kubectl -s https://192.168.1.180:6443 get ns", "kubectl get pods | xargs kubectl delete pod",
            "for p in a b; do kubectl delete pod $p; done", "kubectl config set-context --current --namespace=x",
            "./ok.sh", "bash ok.sh", "./odd.sh", "velero backup get", "kubectl cnpg status x", "kubectl-cnpg status x",
            "kubectl apply -f - <<EOF\na: 1\nEOF",
        ):
            with self.subTest(command):
                self.assertFalse(self.blocked(command), command)

    def test_other_cluster_as_the_current_context(self):
        for command in (
            "kubectl get pods", "/usr/bin/kubectl get ns", "helm list", "k9s", "velero backup get", "stern x",
            "kubectl cnpg status x", "kubectl-cnpg status x", "echo hi; kubectl delete ns x", "echo $(kubectl get ns)",
            "timeout 5 kubectl get ns", "echo x | xargs kubectl delete pod", "bash -c 'kubectl get ns'",
            "bash <<EOF\nkubectl get ns\nEOF", "./ok.sh", "source ok.sh", "bash < ok.sh", "./odd.sh",
            "watch kubectl get ns", "find . -exec kubectl apply -f {} \\;", "eval 'kubectl get ns'",
            "python3 -c \"import os; os.system('kubectl get ns')\"", "helm template x . --validate",
            "f() { kubectl get ns; }; f", "if true; then kubectl get ns; fi", "kubectl version",
        ):
            with self.subTest(command):
                self.assertTrue(self.blocked(command, "work"), command)

    def test_other_cluster_selected_in_the_command(self):
        for command in (
            "kubectl --context work get ns", "kubectl --context=work get ns", "kubectl get ns --cluster work",
            "kubectl get ns --kubeconfig work.conf", "kubectl --server=https://203.0.113.9:6443 get ns",
            "kubectl -s https://203.0.113.9:6443 get ns", "KUBECONFIG=work.conf kubectl get ns",
            "export KUBECONFIG=work.conf; kubectl get ns", "env KUBECONFIG=work.conf helm list",
            "HELM_KUBECONTEXT=work helm list", "helm list --kube-context work", "velero backup get --kubecontext work",
            "kubectl config use-context work", "kubectl config use-context work && kubectl get ns",
            "kubectl config set clusters.lab.server https://203.0.113.9:6443",
            "kubectl config set-context lab --cluster=work", "for c in a b; do kubectl --context $c get ns; done",
            "kubectl --context \"$(cat x)\" get ns", "kubectx work && kubectl get ns",
            "minikube start && kubectl get ns", "minikube kubectl -- get ns", "./bad.sh", "python3 app.py", "./app.py",
            "KUBECONFIG=work.conf ./ok.sh", "KUBECONFIG=work.conf bash -c 'kubectl get ns'",
            "cat > new.sh <<EOF\nkubectl --context work get ns\nEOF\nbash new.sh",
            "alias k='kubectl --context work'",
        ):
            with self.subTest(command):
                self.assertTrue(self.blocked(command), command)

    def test_places_it_cannot_check(self):
        for command in ("ssh host kubectl get ns", "ssh host 'kubectl get ns'", "docker exec c kubectl get ns",
                        "sudo kubectl get ns", "K=kubectl; $K get ns", "kubectl get ns 'unclosed"):
            with self.subTest(command):
                self.assertTrue(self.blocked(command), command)

    def test_only_its_own_test_file_is_exempt(self):
        own = os.path.abspath(__file__)
        shutil.copy(own, self.dir)
        self.assertFalse(self.blocked(f"python3 {own}", "work"))
        for command in ("python3 test_kube_guard.py", f"python3 {own}; kubectl --context work get ns",
                        f"cat > {own} <<EOF\nkubectl --context work get ns\nEOF\npython3 {own}"):
            with self.subTest(command):
                self.assertTrue(self.blocked(command), command)

    def test_no_or_unknown_context(self):
        self.assertTrue(self.blocked("kubectl get ns", "none"))
        self.assertTrue(self.blocked("kubectl get ns", "missing-file"))
        self.assertTrue(self.blocked("kubectl --context nope get ns"))

    def test_commands_without_a_cluster(self):
        for command in (
            "kubectl config view", "kubectl config get-contexts", "kubectl config current-context",
            "kubectl version --client", "kubectl kustomize .", "kubectl get --help", "helm template x .",
            "helm lint .", "helm repo update", "helm dependency build", "which kubectl", "command -v helm",
            "grep -r kubectl .", "echo kubectl get ns", "git commit -m 'run kubectl get ns'", "ls /etc",
            "cat > x.md <<EOF\nkubectl --context work get ns\nEOF", "sudo apt install kubectl",
            "kubectl config use-context lab",
        ):
            with self.subTest(command):
                self.assertFalse(self.blocked(command, "work"), command)


if __name__ == "__main__":
    unittest.main()
