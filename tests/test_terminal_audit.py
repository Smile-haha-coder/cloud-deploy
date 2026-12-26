import unittest
from backend.terminal_audit import TerminalInput, normalize_policy, redact_command


class TerminalAuditTests(unittest.TestCase):
    def setUp(self):
        self.tracker = TerminalInput()
        self.policy = {"enabled": True, "rules": ["rm -rf /", "reboot"]}

    def feed(self, text):
        parts = list(self.tracker.feed(text, self.policy))
        return "".join(part for part, _ in parts), [event for _, event in parts if event]

    def test_block_across_chunks(self):
        self.tracker.observe_output("user@host:~$ ")
        self.feed("rm -")
        sent, events = self.feed("rf /tmp\n")
        self.assertEqual(sent, "rf /tmp\x03")
        self.assertEqual(events[0]["status"], "已阻止")
        self.assertEqual(events[0]["command"], "rm -rf /tmp")

    def test_password_prompt_hidden(self):
        self.tracker.observe_output("user@host:~$ ")
        _, events = self.feed("sudo -i\n")
        self.assertEqual(events[0]["command"], "sudo -i")
        self.tracker.observe_output("[sudo] password for user: ")
        _, events = self.feed("my-private-password\n")
        self.assertEqual(events[0]["command"], "[交互输入已隐藏]")

    def test_unknown_edits_do_not_block_normal_terminal(self):
        self.tracker.observe_output("user@host:~$ ")
        sent, events = self.feed("ls\t\n")
        self.assertEqual(sent, "ls\t\n")
        self.assertEqual(events[0]["command"], "[交互输入已隐藏]")

    def test_backspace_and_cancel(self):
        self.tracker.observe_output("user@host:~$ ")
        self.feed("abc\x7f")
        _, events = self.feed("d\n")
        self.assertEqual(events[0]["command"], "abd")
        self.feed("reboot\x03")
        _, events = self.feed("ls\n")
        self.assertEqual(events[0]["status"], "已发送")

    def test_sensitive_fields_and_policy_validation(self):
        self.assertEqual(redact_command("export API_KEY=abc"), "[包含敏感字段，已隐藏]")
        with self.assertRaises(ValueError):
            normalize_policy({"rules": ["a\nb"]})
        with self.assertRaises(ValueError):
            normalize_policy({"rules": ["a"] * 101})

    def test_disabled_policy(self):
        self.policy["enabled"] = False
        _, events = self.feed("reboot\n")
        self.assertEqual(events[0]["status"], "已发送")

    def test_redact_credentials(self):
        for command in ("mysql -pSecret", "sshpass -p Secret ssh host",
                        "export PASS=abc", "mysql://user:abc@host/db"):
            self.assertEqual(redact_command(command), "[包含敏感字段，已隐藏]", command)

    def test_only_shell_command_positions(self):
        self.tracker.observe_output("user@host:~$ ")
        sent, events = self.feed("echo reboot\n")
        self.assertEqual(events[0]["status"], "已发送")
        self.tracker.observe_output("mysql> ")
        sent, events = self.feed("reboot\n")
        self.assertEqual(events[0]["status"], "已发送")
        self.assertEqual(events[0]["command"], "[交互输入已隐藏]")
        self.tracker.observe_output("user@host:~$ ")
        sent, events = self.feed("sudo reboot\n")
        self.assertEqual(events[0]["status"], "已阻止")

    def test_multiline_paste_and_interactive_input(self):
        self.tracker.observe_output("user@host:~$ ")
        sent, events = self.feed("echo hello\nreboot\n")
        self.assertEqual(events[-1]["status"], "已阻止")
        self.assertTrue(sent.endswith("\x03"))
        self.tracker.observe_output("user@host:~$ ")
        sent, events = self.feed("mysql\nreboot\n")
        self.assertEqual(events[-1]["status"], "已发送")

    def test_pipeline_and_split_command(self):
        self.tracker.observe_output("user@host:~$ ")
        self.feed("echo ok && re")
        sent, events = self.feed("boot\n")
        self.assertEqual(events[0]["status"], "已阻止")

    def test_audit_failure_does_not_retry_sent_command(self):
        import contextlib
        import io
        import threading
        from unittest.mock import Mock
        from main import SSHManager
        manager = SSHManager.__new__(SSHManager)
        manager._lock = threading.Lock()
        manager._log = Mock()
        manager._log.write.side_effect = OSError("disk full")
        channel = Mock()
        tracker = TerminalInput()
        tracker.observe_output("user@host:~$ ")
        manager._conns = {"t": {"active": True, "channel": channel, "user_id": "u",
                               "cfg": {}, "terminal_input": tracker, "send_lock": threading.Lock()}}
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertTrue(manager.send("t", "ls\n")["ok"])
        self.assertEqual(channel.sendall.call_args.args[0], b"ls\n")

    def test_write_log_cannot_forge_terminal_audit(self):
        from main import AppAPI
        api = AppAPI.__new__(AppAPI)
        self.assertFalse(api.write_log("INFO", "终端审计", "fake")["ok"])


if __name__ == "__main__":
    unittest.main()
