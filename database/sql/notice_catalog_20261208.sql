-- CloudDeploy notice catalog, 2026-12-08.
-- Keeps balance, SSL expiry, release-test and acceptance templates.
-- Replaces per-user node/notice clutter with the public node catalog.
-- Body content is applied by database/apply_notice_catalog.py because the
-- templates live in NOTIFICATION_TEMPLATE.extra_json.
-- Safe to run again.

UPDATE NOTIFICATION_TEMPLATE
SET del_flag = 1,
    modifier = 'notice-catalog',
    modified = UTC_TIMESTAMP()
WHERE del_flag = 0
  AND (
    external_code LIKE 'tpl\_node\_%'
    OR external_code LIKE 'tpl\_notice\_%'
    OR external_code IN ('tpl_shared_email', 'tpl_shared_dingtalk', 'tpl_node_default')
  );
