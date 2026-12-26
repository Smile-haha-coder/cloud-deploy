"""Swarm path replaces must emit placement constraints as a YAML list."""
import unittest

from main import AppAPI

try:
    import yaml
except ImportError:
    yaml = None


SWARM = """\
services:
  cloud-app:
    image: cloud-app-prod:3.5.0_release  # 部署的 Docker 镜像名称与版本号
    deploy:
      replicas: 1
      placement:
        constraints:
          - node.role == manager
        preferences:
          - spread: node.labels.zone
      restart_policy:
        condition: any
"""


class SwarmYamlReplaceTests(unittest.TestCase):
    def test_flow_constraints_become_block_list_without_wrapping_quotes(self):
        out = AppAPI._apply_swarm_path_replaces(SWARM, [{
            'path': 'services.cloud-app.deploy.placement.constraints',
            'value': '[node.role == worker, node.hostname == worker2]',
        }])
        self.assertNotIn('"[node.role == worker, node.hostname == worker2]"', out)
        self.assertNotIn("constraints: [", out)
        self.assertIn('          - node.role == worker\n', out)
        self.assertIn('          - node.hostname == worker2\n', out)
        self.assertNotIn('node.role == manager', out)
        self.assertIn('preferences:', out)
        self.assertIn('- spread: node.labels.zone', out)
        self.assertIn('replicas: 1', out)
        self.assertIn('image: cloud-app-prod:3.5.0_release', out)
        if yaml is not None:
            data = yaml.safe_load(out)
            self.assertEqual(
                data['services']['cloud-app']['deploy']['placement']['constraints'],
                ['node.role == worker', 'node.hostname == worker2'],
            )

    def test_quoted_flow_items_are_not_wrapped_as_one_string(self):
        text = SWARM.replace(
            '        constraints:\n          - node.role == manager\n',
            '        constraints: ["node.role == manager"]\n',
        )
        out = AppAPI._apply_swarm_path_replaces(text, [{
            'path': 'services.cloud-app.deploy.placement.constraints',
            'value': '["node.role == worker", "node.hostname == worker2"]',
        }])
        self.assertNotIn('constraints: "', out)
        self.assertIn('- node.role == worker', out)
        self.assertIn('- node.hostname == worker2', out)
        self.assertNotIn('node.role == manager', out)

    def test_missing_constraints_key_is_inserted_as_list(self):
        text = SWARM.replace(
            '        constraints:\n          - node.role == manager\n',
            '',
        )
        out = AppAPI._apply_swarm_path_replaces(text, [{
            'path': 'services.cloud-app.deploy.placement.constraints',
            'value': '[node.role == worker, node.hostname == worker2]',
        }])
        self.assertIn('constraints:\n', out)
        self.assertIn('- node.role == worker', out)
        self.assertIn('preferences:', out)
        self.assertNotIn('"[node.role', out)

    def test_empty_list_stays_a_list(self):
        out = AppAPI._apply_swarm_path_replaces(SWARM, [{
            'path': 'services.cloud-app.deploy.placement.constraints',
            'value': '[]',
        }])
        self.assertIn('constraints: []', out)
        self.assertNotIn('node.role == manager', out)
        self.assertIn('preferences:', out)

    def test_scalar_and_list_item_replaces_keep_previous_behavior(self):
        text = SWARM + (
            '    environment:\n'
            '      - TZ=UTC\n'
            '      - LANG=C\n'
        )
        out = AppAPI._apply_swarm_path_replaces(text, [
            {'path': 'services.cloud-app.image', 'value': 'cloud-app-prod:3.6.0_release'},
            {'path': 'services.cloud-app.deploy.replicas', 'value': '3'},
            {'path': 'services.cloud-app.deploy.restart_policy.condition',
             'value': 'hello world'},
            {'path': 'services.cloud-app.environment.- TZ', 'value': 'Asia/Shanghai'},
        ])
        self.assertIn('image: cloud-app-prod:3.6.0_release', out)
        self.assertIn('replicas: 3', out)
        self.assertIn('condition: "hello world"', out)
        self.assertIn('- TZ=Asia/Shanghai', out)
        self.assertIn('- LANG=C', out)
        self.assertIn('constraints:', out)
        self.assertNotIn('constraints: "', out)


if __name__ == '__main__':
    unittest.main()
