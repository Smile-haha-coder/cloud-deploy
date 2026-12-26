"""Indexes used by bounded operational history queries and the task queue."""
from backend.diagnostics import LOG, mysql_error_code


# InnoDB implicitly appends the primary key to secondary indexes. This also
# covers the id tie-breaker when ORDER BY scans the time and id in one direction.
PERFORMANCE_INDEXES = {
    'BASTION_SESSION': {'ix_bastion_live_pool': 'del_flag,expires_at,machine_id'},
    'TASK_DEFINITION': {
        'ix_task_def_list': 'del_flag,next_run_at',
        'ix_task_def_owner_list': 'owner_user_id,del_flag,next_run_at',
    },
    'TASK_RUN': {
        'ix_task_run_type_queue': 'task_type,status_code,del_flag,enqueued_at',
        'ix_task_run_list': 'del_flag,enqueued_at',
        'ix_task_run_owner_list': 'owner_user_id,del_flag,enqueued_at',
        'ix_task_run_status_list': 'status_code,del_flag,enqueued_at',
        'ix_task_run_owner_status_list': 'owner_user_id,status_code,del_flag,enqueued_at',
        'ix_task_run_running_scope': 'owner_user_id,task_type,status_code,del_flag',
    },
    'TASK_RUN_LOG': {'ix_task_log_visible': 'run_id,del_flag,logged_at'},
    'MACHINE_SAMPLE': {'ix_machine_sample_history': 'machine_id,del_flag,sampled_at',
                       'ix_machine_sample_retention': 'source_code,sampled_at'},
    'DEPLOYMENT': {
        'ix_deployment_region_history': 'scope_user_id,region_id,del_flag,ordinal',
        'ix_deployment_external': 'external_code,del_flag',
    },
    'RELEASE_MILESTONE': {
        'ix_milestone_service_history': 'scope_user_id,service_code,region_id,del_flag,ordinal',
    },
    'MONITOR_CHECK': {'ix_monitor_check_history': 'del_flag,checked_at'},
    'OPS_EVENT': {
        'ix_ops_event_list': 'del_flag,event_at',
        'ix_ops_event_owner_list': 'owner_user_id,del_flag,event_at',
    },
}


def install_performance_indexes(store, cursor):
    """Install missing indexes under the existing startup lock."""
    marks = ','.join('%s' for _ in PERFORMANCE_INDEXES)
    cursor.execute('SELECT TABLE_NAME, INDEX_NAME, COLUMN_NAME FROM information_schema.STATISTICS '
                   f'WHERE TABLE_SCHEMA=DATABASE() AND UPPER(TABLE_NAME) IN ({marks}) '
                   'ORDER BY TABLE_NAME, INDEX_NAME, SEQ_IN_INDEX', tuple(PERFORMANCE_INDEXES))
    existing = {}
    for table, name, column in cursor.fetchall():
        existing.setdefault((table.upper(), name.lower()), []).append(column.lower() if column else '')
    pending = {}
    for table, indexes in PERFORMANCE_INDEXES.items():
        missing = []
        for name, columns in indexes.items():
            current = existing.get((table, name))
            if current is None:
                missing.append((name, columns))
            elif current != columns.split(','):
                LOG.warning('mysql.index_mismatch table=%s index=%s', table, name)
        if missing:
            pending[table] = missing
    if not pending:
        return
    cursor.execute('SELECT @@SESSION.lock_wait_timeout')
    timeout = int(cursor.fetchone()[0])
    cursor.execute('SET SESSION lock_wait_timeout=5')
    try:
        for table, indexes in pending.items():
            clauses = ', '.join(f'ADD INDEX `{name}` ({columns})' for name, columns in indexes)
            try:
                cursor.execute(f'ALTER TABLE `{table}` {clauses}, ALGORITHM=INPLACE, LOCK=NONE')
            except store._driver.MySQLError as exc:
                code = mysql_error_code(exc)
                if code not in {1044, 1142, 1205, 1213, 1227, 1846}:
                    raise
                LOG.warning('mysql.index_deferred table=%s error_code=%s', table, code)
            else:
                LOG.info('mysql.index_installed table=%s count=%s', table, len(indexes))
    finally:
        cursor.execute('SET SESSION lock_wait_timeout=%s', (timeout,))
