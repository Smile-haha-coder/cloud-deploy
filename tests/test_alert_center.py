import unittest
from unittest.mock import patch

from backend.alert_history import center_page


class CenterTest(unittest.TestCase):
    def page(self, rows, query='', page=1, **filters):
        with patch('time.time', return_value=100000):
            return center_page(rows, query, filters, page, 1)

    def test_new_round_is_separate_and_recovery_closes_previous_alarms(self):
        rows = [dict(id=str(i), incident_key='k', status='recovered' if i == 3 else 'alert',
                     at=str(i), ts=i) for i in (4, 3, 2, 1)]
        result = self.page(rows)
        self.assertEqual((result['total'], result['states']['open'], result['states']['recovered']), (2, 1, 1))
        previous = self.page(rows, '2')['items'][0]
        self.assertEqual(previous['first_at'], '1')
        self.assertEqual(previous['state'], 'recovered')
        self.assertEqual([row['id'] for row in previous['archives']], ['3', '2', '1'])

    def test_counts_before_pagination_and_expired_mute(self):
        rows = [dict(id=str(i), kind='swarm_restart', region='C', disposition={'state': s, 'until': 100})
                for i, s in enumerate(('muted', 'maintenance', 'suppressed', 'acknowledged'))]
        result = self.page(rows, page=2, region='C')
        self.assertEqual(result['categories']['swarm'], 4)
        self.assertEqual(result['states']['open'], 1)
        self.assertEqual(result['states']['muted'], 0)
        self.assertEqual(result['items'][0]['state'], 'maintenance')
        self.assertEqual(self.page(rows, status='suppressed')['total'], 1)
        self.assertEqual(self.page(rows, region='B')['total'], 0)

    def test_filter_by_range_type_and_machine(self):
        rows = [dict(id='a', kind='docker_service', ts=99990000, machines=[dict(region='R', role='host')]),
                dict(id='b', kind='heartbeat', ts=1)]
        self.assertEqual(self.page(rows, 'host', region='R', category='docker')['total'], 1)
        self.assertEqual(self.page(rows, range='24h')['total'], 1)
        self.assertEqual(self.page(rows, category='node')['items'][0]['id'], 'b')
