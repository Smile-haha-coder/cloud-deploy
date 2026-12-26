import unittest

from backend.alert_mail import incident_html, render


class SnapshotFormatter:
    @staticmethod
    def _node_snapshot_size_kb(value):
        return str(value) if value is not None else "—"

    @staticmethod
    def _node_snapshot_percent_text(value):
        return f"{float(value):.1f}%" if value is not None else "—"

    @staticmethod
    def _node_snapshot_time(value):
        return str(value)

    @staticmethod
    def _node_snapshot_rate(value):
        return str(value) if value is not None else "—"

    @staticmethod
    def _node_root_mount(node):
        return {}

    @staticmethod
    def _node_v8_metrics(node):
        item = {"pct": "—", "sub": "—", "total": "—", "used": "—", "avail": "—"}
        return {"os": "Linux", "uptime": "1 day", "load": "1.0",
                **{key: item for key in ("cpu", "mem", "swap", "disk", "inode")}}


class AlertMailLayoutTests(unittest.TestCase):
    def test_running_container_table_sorts_cpu_and_marks_only_headers(self):
        hit = {"kind": "resource", "_snapshot_nodes": [{
            "stats": {"mem_total": 1048576},
            "containers": [
                {"Names": "slow", "State": "running"},
                {"Names": "dead", "State": "exited"},
                {"Names": "fast", "Status": "Up 3 minutes"},
            ],
            "container_stats": [
                {"Name": "slow", "CPUPerc": "2.00%", "MemUsage": "1MiB / 2MiB"},
                {"Name": "fast", "CPUPerc": "90.00%", "MemUsage": "2MiB / 2MiB"},
            ],
        }]}
        html = render(SnapshotFormatter(), hit)
        self.assertNotIn("dead", html)
        self.assertLess(html.index("fast"), html.index("slow"))
        self.assertEqual(html.count("<!--cdp-sort-cpu-->CPU<!--/cdp-sort-->"), 1)
        self.assertEqual(html.count("<!--cdp-sort-share-->系统占比<!--/cdp-sort-->"), 1)
        self.assertIn("按 CPU 降序", html)

    def test_stopped_container_is_visible_in_incident(self):
        hit = {"kind": "docker_service", "service": "api", "_service_evidence": {
            "containers": [{"name": "api-1", "state": "exited", "node": "worker",
                            "error": "failed <reason>"}]},
            "_docker_diagnostics": [{"node": "worker", "lines": ["log <script>", "token=secret-value"]}]}
        html = incident_html(SnapshotFormatter(), hit)
        self.assertIn("api-1", html)
        self.assertIn("exited", html)
        self.assertIn("failed &lt;reason&gt;", html)
        self.assertIn("log &lt;script&gt;", html)
        self.assertNotIn("secret-value", html)
        self.assertIn("[REDACTED]", html)
        self.assertIn('class="cd-service-incident"', html)

    def test_docker_collection_does_not_expose_unrelated_containers(self):
        hit = {"kind": "docker_service", "service": "@docker", "recovery": True,
               "_service_evidence": {"containers": [{"name": "unrelated"}],
                                     "nodes": [{"role": "worker"}]},
               "_snapshot_nodes": [{"containers": [{"Names": "unrelated", "State": "running"}]}]}
        html = render(SnapshotFormatter(), hit)
        self.assertNotIn("@docker", html)
        self.assertNotIn("unrelated", html)
        self.assertNotIn("故障对象", html)
        self.assertIn("恢复对象", html)
        self.assertIn("Docker 容器状态采集", html)

    def test_swarm_faulty_tasks_precede_healthy_tasks(self):
        hit = {"kind": "swarm_restart", "service": "stack.api", "_service_evidence": {
            "replicas_text": "1/2", "tasks": [
                {"name": "healthy", "current": "Running", "desired": "Running"},
                {"name": "broken", "current": "Failed", "error": "exit 1"},
            ]}}
        html = incident_html(SnapshotFormatter(), hit)
        self.assertLess(html.index("broken"), html.index("healthy"))
        self.assertIn("exit 1", html)
        self.assertIn("1/2", html)

    def test_missing_process_container_is_dash(self):
        hit = {"kind": "resource", "metric": "cpu", "_snapshot_nodes": [{
            "stats": {"cpu": 99}, "cpu_top": [{"name": "java", "pid": 1, "cpu": 50}]}]}
        html = render(SnapshotFormatter(), hit)
        self.assertIn("关联容器", html)
        self.assertIn(">-</td>", html)


if __name__ == "__main__":
    unittest.main()
