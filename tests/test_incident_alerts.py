import tempfile
import unittest
from pathlib import Path
from backend import incident_logs, alert_history
import time
from unittest.mock import Mock, patch
from types import SimpleNamespace
from app_scheduler import AppScheduler


def fixture(multiple=False):
    s = AppScheduler.__new__(AppScheduler)
    s.api = SimpleNamespace(
        get_sessions=Mock(return_value=[]),
        append_ops_alert_record=Mock(),
        send_ops_notify=Mock(return_value={"ok": True}),
        _L=Mock(),
    )
    now = int(time.time())
    roles = ["worker1", "worker2"]
    stats = dict(
        cpu=96,
        mem_total=8192000,
        mem_used=4400000,
        cores=4,
        disk_total=204800000,
        disk_used=120000000,
        disk_pct=59,
        cpu_sys=14,
        cpu_user=82,
        net_rx_rate=72323,
    )
    rows = {
        ("CN", role): dict(
            state="ok",
            sampled_at=now,
            stats=dict(stats),
            resources_at=now,
            resources={
                "cpu_top": [
                    dict(
                        pid=123,
                        name="java",
                        cpu=75,
                        mem=38,
                        rss_kb=1234567,
                        workload="cloud-app.jar",
                        user="app",
                    )
                ],
                "docker": {
                    "containers": [
                        dict(
                            Names="orders",
                            Image="app:1",
                            Status="Up 4 days",
                            State="running",
                        )
                    ],
                    "stats": [
                        dict(
                            Name="orders",
                            CPUPerc="84%",
                            MemUsage="1.2GiB / 2GiB",
                            MemPerc="60%",
                        )
                    ],
                },
            },
        )
        for role in roles
    }
    pool = SimpleNamespace(
        read=Mock(return_value=rows),
        managed_pairs=lambda pairs: set(pairs),
        fresh_seconds=25,
        detail_fresh_seconds=180,
    )
    s.machine_pool = pool
    s._node_alert_site_url = lambda: "https://example.invalid"
    cfg = {
        "regions": {
            "CN": {
                "name": "中国大陆",
                "machines": [dict(id=role, role=role) for role in roles],
            }
        }
    }
    rule = dict(
        id="test",
        name="CPU",
        type="resource",
        group_id="machine_pool",
        metric="cpu",
        threshold=90,
        duration_sec=0,
        channels=["email"],
        channel_account_ids={"email": "smtp"},
        channel_template_ids={"email": "tpl_resource_node_email"},
        cooldown_sec=600,
        snapshot_top=True,
        snapshot_docker=True,
    )
    mon = dict(
        node_alerts={
            "rules": [rule],
            "groups": [{"id": "machine_pool", "name": "采集机器池"}],
        },
        _node_history_revision=1,
        notify=dict(accounts=[dict(id="smtp", type="email")]),
    )
    if multiple:
        cfg["regions"]["EU"] = dict(
            name="欧洲", machines=[dict(id="eu", role="worker3")]
        )
        rows["EU", "worker3"] = dict(rows["CN", "worker1"])

    def tick():
        return s._run_node_alerts("alice", cfg, mon)

    return s, rows, rule, tick


class IncidentAlerts(unittest.TestCase):
    def test_pool_separate_notifications_and_recovery(self):
        s, rows, rule, tick = fixture()
        rule["aggregate"] = "avg"
        rows["CN", "worker2"]["stats"]["cpu"] = 12
        tick()
        rows["CN", "worker2"]["stats"]["cpu"] = 97
        tick()
        tick()
        self.assertEqual(s.api.send_ops_notify.call_count, 2)
        records = [
            call.args[0] for call in s.api.append_ops_alert_record.call_args_list
        ]
        self.assertEqual(
            [r["machines"][0]["role"] for r in records], ["worker1", "worker2"]
        )
        self.assertEqual(len({r["incident_key"] for r in records}), 2)
        (group,) = alert_history.history_groups(records, "", {})
        self.assertEqual(
            (group["name"], group["count"], group["dynamic"]), ("中国大陆", 2, True)
        )
        for call, row in zip(s.api.send_ops_notify.call_args_list, records):
            html = call.args[0]["targets"][0]["body_html"]
            for value in [
                "cd-incident",
                "cd-res",
                "Docker 容器",
                "cloud-app.jar",
                "ops_record=" + row["id"],
            ]:
                self.assertIn(value, html)
        rows["CN", "worker1"]["stats"]["cpu"] = 2
        tick()
        self.assertEqual(s.api.send_ops_notify.call_count, 2)
        rows["CN", "worker1"]["sampled_at"] += 30
        with patch("app_scheduler.time.time", return_value=rows["CN", "worker1"]["sampled_at"]):
            self.assertEqual(tick()["recoveries"], 1)
        rows["CN", "worker1"]["stats"]["cpu"] = 98
        tick()
        self.assertEqual(s.api.send_ops_notify.call_count, 4)

    def test_docker_evidence_reused(self):
        s, rows, rule, tick = fixture()
        rule.update(
            type="docker_service",
            service_name="orders",
            incident_logs=dict(enabled=True),
        )
        container = rows["CN", "worker1"]["resources"]["docker"]["containers"][0]
        with patch.object(incident_logs, "start", return_value="test-key") as start:
            start.side_effect = lambda *_: self.assertFalse(s.api.send_ops_notify.called) or "test-key"
            container.update(State="exited", Status="Exited")
            tick()
            tick()
            container.update(State="running", Status="Up")
            self.assertEqual(tick()["recoveries"], 0)
            row = rows["CN", "worker1"]
            row["resources_at"] += 30
            row["sampled_at"] += 30
            with patch("app_scheduler.time.time", return_value=row["sampled_at"]):
                self.assertEqual(tick()["recoveries"], 1)
            start.assert_called_once()
        records = [
            call.args[0] for call in s.api.append_ops_alert_record.call_args_list
        ]
        self.assertEqual([r["status"] for r in records], ["alert", "recovered"])
        self.assertTrue(all(r["evidence_id"] == "test-key" for r in records))

    def test_matching_docker_diagnostics_are_archived_without_a_second_command(self):
        node = dict(region="CN", role="api", id="one")
        lines = ["Docker OOMKilled=true"] + [f"ERROR {i}" for i in range(100)]
        hit = {"kind": "docker_service", "service": "orders", "_snapshot_nodes": [node],
               "_docker_diagnostics": [dict(node, lines=lines)]}
        with patch.object(incident_logs, "save") as save, patch.object(incident_logs, "_workers") as workers:
            self.assertTrue(incident_logs.start(Mock(), "alice", hit, (5, 1)))
            workers.submit.assert_not_called()
            self.assertEqual(save.call_args.args[0]["nodes"][0]["lines"], lines)
        archived = alert_history.build_snapshot(hit)["nodes"][0]["diagnostics"]["lines"]
        self.assertEqual(archived, lines[:1] + lines[-30:])

    def test_archive_scope_expiry_and_encryption(self):
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.object(incident_logs, "root", return_value=Path(tmp) / "logs"),
            patch.object(incident_logs, "_next_cleanup", 0),
            patch.object(incident_logs, "_workers") as workers,
        ):
            pool = Mock()
            pool.collect_incident.return_value = {"lines": ["Docker OOMKilled=true"]}
            workers.submit.side_effect = lambda fn, *args: fn(*args)
            hit = {
                "service": "orders",
                "_snapshot_nodes": [dict(region="CN", role="api", id="one")],
            }
            key = incident_logs.start(pool, "alice", hit, (5, 1))
            file = Path(tmp) / "logs" / (key + ".bin")
            self.assertNotIn(b"OOMKilled", file.read_bytes())
            self.assertNotIn("nodes", incident_logs.read(key, "alice", lambda n: False))
            self.assertNotIn("nodes", incident_logs.read(key, "bob", lambda n: True))
            self.assertIn(
                "OOM", incident_logs.read(key, "alice", lambda n: True)["analysis"]
            )
            with patch("time.time", return_value=time.time() + 90000):
                self.assertNotIn(
                    "nodes", incident_logs.read(key, "alice", lambda n: True)
                )
                incident_logs.purge()
                self.assertFalse(file.exists())
            pool.collect_incident.assert_called_once()

    def test_reject_untrusted_input(self):
        self.assertIsNone(
            incident_logs.policy(
                {"type": "resource", "incident_logs": {"enabled": True}}
            )
        )
        for service in ["x;echo test", "*", "--help", "../etc", ""]:
            with self.assertRaises(ValueError):
                incident_logs.collector(service, 5)
        code = incident_logs.collector("app.1", 5)
        compile(code, "incident", "exec")
        self.assertNotIn("docker logs", code)

    def test_swarm_same_service_is_independent_even_within_one_region(self):
        s, rows, rule, tick = fixture(True)
        rule.update(type="swarm_restart", service_name="orders")
        for row in rows.values():
            row["swarm"] = dict(
                collected_at=row["sampled_at"],
                snapshot={"services": [{"name": "orders", "replicas": "0/1"}]},
            )
        result = tick()
        self.assertEqual(result["alerts"], 3)
        self.assertEqual({hit["machine_id"] for hit in result["hits"]}, {"worker1", "worker2", "eu"})
        self.assertEqual(s.api.append_ops_alert_record.call_count, 3)
        self.assertEqual(
            {c.args[0]["group"] for c in s.api.append_ops_alert_record.call_args_list},
            {"中国大陆", "欧洲"},
        )

    def test_overlap_does_not_send_twice(self):
        s, rows, rule, tick = fixture()
        rule.update(group_ids=["machine_pool", ""])
        self.assertEqual(tick()["alerts"], 2)
        s.api.send_ops_notify.assert_called_once()
        target, = s.api.send_ops_notify.call_args.args[0]["targets"]
        self.assertEqual(len(target["meta"]["items"]), 2)
        self.assertEqual(s.api.append_ops_alert_record.call_count, 2)

    def test_collect_limit_and_redaction(self):
        import io
        import json
        import os
        import datetime
        import contextlib

        cid = "f" * 64
        stamp = datetime.datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%SZ")
        line = (
            json.dumps(
                {"time": stamp, "log": "OutOfMemoryError password=secret token=private"}
            ).encode()
            + b"\n"
        )
        script = incident_logs.collector("api", 5)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "containers" / cid / (cid + "-json.log")
            path.parent.mkdir(parents=True)
            path.write_bytes(line * 4000)
            data = f"{cid}|exited|137|true|3|json-file|{path.as_posix()}"
            out = io.StringIO()
            with (
                patch("signal.alarm", create=True),
                patch.object(os, "O_NOFOLLOW", 0, create=True),
                patch.object(os, "O_NONBLOCK", 0, create=True),
                patch("subprocess.Popen") as proc,
                contextlib.redirect_stdout(out),
            ):
                child = proc.return_value.__enter__.return_value
                child.stdout.read.side_effect = [data.encode(), b""]
                child.wait.return_value = 0
                with self.assertRaises(SystemExit):
                    exec(script, {})
            doc = json.loads(out.getvalue())
            self.assertEqual(len(doc["lines"]), 200)
            self.assertIn("OutOfMemoryError", doc["lines"][-1])
            self.assertNotIn("secret", out.getvalue())
            self.assertNotIn("private", out.getvalue())
