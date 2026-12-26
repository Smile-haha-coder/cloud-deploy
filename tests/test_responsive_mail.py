from unittest import TestCase

from main import _ops_notify_email_page


class ResponsiveMailTests(TestCase):
    def test_layouts_preserve_body_and_include_viewport(self):
        content = '<pre>node-01: {{content}} &amp; $&amp;</pre>'
        for layout, marker in [('clean', 'cd-title'), ('script', 'cd-content'), ('v8', 'cd-incident')]:
            with self.subTest(layout=layout):
                page = _ops_notify_email_page({'email_layout': layout, 'body_html': content}, 'Alert', '')
                self.assertEqual(page.count(content), 1)
                self.assertEqual(page.count('name="viewport"'), 1)
                self.assertIn('@media only screen', page)
                self.assertIn(marker, page)
                self.assertEqual(page.count('<h1'), int(layout == 'clean'))

    def test_script_empty_html_escapes_plain_text(self):
        page = _ops_notify_email_page({'email_layout': 'script'}, 'Report', '<node>\nOK')
        self.assertIn('&lt;node&gt;<br>OK', page)
