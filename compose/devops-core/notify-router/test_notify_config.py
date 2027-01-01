#!/usr/bin/env python3
import os
import tempfile
import unittest

import notify_config


SAMPLE = """# notify-client config
client:
  name: plane-ntfy-client
  router_url: https://plane.kosmosys.work
  state_path: /var/lib/notify-client/client-id
  token_env: NOTIFY_API_TOKEN
  allowed_http_hosts:
    - hooks.kosmosys.work
    - second.example
  poll_wait: 5
  reconnect_seconds: 1.5
actions:
  approve:
    type: webhook
    url: https://hooks.kosmosys.work/approve
    method: POST
    timeout: 10
    headers:
      X-Notify-Source: plane-ntfy-client
  restart:
    type: command
    argv:
      - /usr/local/lib/notify-client/actions/restart.sh
      - --graceful
    timeout: 30
"""


class NotifyConfigTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = os.path.join(self.tmp.name, "notify-client.yaml")
        with open(self.path, "w", encoding="utf-8") as fh:
            fh.write(SAMPLE)

    def test_load_agent_config_yaml(self):
        config = notify_config.load_agent_config(self.path)
        client = config["client"]
        self.assertEqual(client["name"], "plane-ntfy-client")
        self.assertEqual(client["router_url"], "https://plane.kosmosys.work")
        self.assertEqual(client["allowed_http_hosts"], ["hooks.kosmosys.work", "second.example"])
        self.assertEqual(client["poll_wait"], 5.0)
        self.assertEqual(client["reconnect_seconds"], 1.5)
        self.assertEqual(config["actions"]["approve"]["type"], "webhook")
        self.assertEqual(config["actions"]["approve"]["headers"], {"X-Notify-Source": "plane-ntfy-client"})
        self.assertEqual(
            config["actions"]["restart"]["argv"],
            ["/usr/local/lib/notify-client/actions/restart.sh", "--graceful"],
        )

    def test_resolve_token_from_env_or_file(self):
        token_path = os.path.join(self.tmp.name, "token")
        with open(token_path, "w", encoding="utf-8") as fh:
            fh.write("file-token\n")
        cfg = {"token_env": "NOTIFY_TEST_TOKEN", "token_file": token_path}
        old = os.environ.pop("NOTIFY_TEST_TOKEN", None)
        try:
            self.assertEqual(notify_config.resolve_token(cfg), "file-token")
            os.environ["NOTIFY_TEST_TOKEN"] = "env-token"
            self.assertEqual(notify_config.resolve_token(cfg), "env-token")
        finally:
            if old is not None:
                os.environ["NOTIFY_TEST_TOKEN"] = old
            else:
                os.environ.pop("NOTIFY_TEST_TOKEN", None)

    def test_config_dir_names_match_client_name_and_unique_state(self):
        config_dir = os.path.join(self.tmp.name, "clients.d")
        os.makedirs(config_dir)
        template = (
            "client:\n"
            "  name: {name}\n"
            "  router_url: https://plane.kosmosys.work\n"
            "actions:\n"
        )
        for name in ("plane-ntfy-client", "devtools-ntfy-client"):
            with open(os.path.join(config_dir, name + ".yaml"), "w", encoding="utf-8") as fh:
                fh.write(template.format(name=name))
        entries = notify_config.load_agent_configs_dir(config_dir)
        self.assertEqual(
            [entry["config"]["client"]["name"] for entry in entries],
            ["devtools-ntfy-client", "plane-ntfy-client"],
        )
        self.assertEqual(
            entries[0]["config"]["client"]["state_path"],
            "/var/lib/notify-client/devtools-ntfy-client/client-id",
        )

        wrong_name = os.path.join(config_dir, "wrong-name.yaml")
        with open(wrong_name, "w", encoding="utf-8") as fh:
            fh.write(template.format(name="plane-ntfy-client"))
        with self.assertRaises(notify_config.ConfigError):
            notify_config.load_agent_configs_dir(config_dir)
        os.unlink(wrong_name)

        dup = os.path.join(config_dir, "plane-ntfy-client.yaml")
        with open(dup, "w", encoding="utf-8") as fh:
            fh.write(
                "client:\n"
                "  name: plane-ntfy-client\n"
                "  router_url: https://plane.kosmosys.work\n"
                "  state_path: /var/lib/notify-client/devtools-ntfy-client/client-id\n"
                "actions:\n"
            )
        with self.assertRaises(notify_config.ConfigError):
            notify_config.load_agent_configs_dir(config_dir)

    def test_rejects_invalid_action_and_tabs(self):
        bad_path = os.path.join(self.tmp.name, "bad.yaml")
        with open(bad_path, "w", encoding="utf-8") as fh:
            fh.write(
                "client:\n"
                "  name: test-client\n"
                "  router_url: https://plane.kosmosys.work\n"
                "actions:\n"
                "  bad:\n"
                "    type: shell\n"
            )
        with self.assertRaises(notify_config.ConfigError):
            notify_config.load_agent_config(bad_path)

        with open(bad_path, "w", encoding="utf-8") as fh:
            fh.write("client:\n\tname: test-client\n")
        with self.assertRaises(notify_config.ConfigError):
            notify_config.load_agent_config(bad_path)


if __name__ == "__main__":
    unittest.main()
