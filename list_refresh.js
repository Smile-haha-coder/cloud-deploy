/* Existing page loaders share the same entry, manual and mutation refresh path. */
(() => {
  const ui = window.CdpFeedback;
  // Select rendered data items only. Toolbars, filters and pagers remain usable.
  // Ordinary table bodies are handled automatically by CdpFeedback.
  const cards = selector => [{selector, kind:'card', direct:true}];
  ui.registerLayouts({
    dashboard: cards('.ds-node-row, .ds-priority-list > .ds-priority-item, .ds-kpi'),
    scheduler: cards('#scheduler-tasks > .ws-task'),
    deploy: cards('.dep-entry-card, .dep-job-card, .rb-job-card'),
    milestones: cards('.ms-history-version, .ms-service-card'),
    scripts: cards('.ws-script-card, .db-cron-row'),
    logs: cards('#loki-results > .loki-result, .terminal-audit-row'),
    upload: cards('.mo-file-row'),
    bastion: cards('.ws-bas-region-bar'),
    monitoralerts: [{selector:'.ma-history-record-row', kind:'columns', direct:true},
      ...cards('.ma-record-group > summary, .ac-policy-row, .ac-window-row')],
    nodemon: cards('.nm-resource-card, .nm-process-card'),
    dkops: cards('.dkc-container-card'),
    swarm: cards('.dkc-recent-row, .sw-service-card'),
    opsmon: cards('.opsmon-digest-card, .opsmon-ssl-card'),
    notify: cards('.opsmon-notify-log-item'),
    users: cards('.um-stat'),
    external: cards('.um-external-log-item'),
    config: cards('.cfg-collection-item'),
  });
  async function configuration(page, fields, render, reason) {
    if (page === 'config' && _cfgDirty) {
      if (reason === 'manual') toast('info', '请先保存当前编辑', '保存后可重新读取列表');
      return;
    }
    const user = getActiveUserId();
    const snapshot = await cdpApiCall('get_config', user);
    if (!snapshot || snapshot.ok === false) throw Error(snapshot?.error || '读取配置失败');
    if (getActiveUserId() !== user || !document.getElementById('page-'+page)?.classList.contains('active')) return;
    if (page === 'config' && _cfgDirty) return;
    let changed = false;
    for (const field of fields) {
      if (!Object.hasOwn(snapshot, field) || JSON.stringify(CFG[field]) === JSON.stringify(snapshot[field])) continue;
      CFG[field] = snapshot[field];
      changed = true;
    }
    if (changed) render();
  }

  ui.register({
    dashboard: () => workspaceRefreshDashboard(false),
    users: reason => configuration('users', ['users','roles','user_groups'], rUsers, reason),
    config: reason => machinePoolSettingsActive()
      ? machinePoolSettingsRefresh(reason === 'manual')
      : configuration('config', ['regions','upload','deploy','global','terminal','ssh_hosts','machine_creds','region_creds'], rConfig, reason),
    bastion: () => basRefreshSharedSessions({manual:true,silent:true}),
    scheduler: () => Promise.all([workspaceRefreshRuntime(false),TaskPage.refresh()]),
    deploy: () => {
      if (depActiveView === 'list') return loadDepHist(true);
      if (depActiveView === 'queue') return rDepJobs(true);
    },
    milestones: () => msRefresh(false),
    scripts: () => window.DatabaseCron?.refreshActive(),
    logs: () => rLogs(),
    upload: async reason => {
      if (ulMainTabId === 'browse') return moRefresh();
      if (ulActiveView === 'form' && !ulIsFormLocked()) {
        return configuration('upload',['upload'],()=>{ensureUploadCfg();rUlTargets('ul')},reason);
      }
      if (ulActiveView !== 'list') return;
      const user = getActiveUserId();
      const rows = await loadUlHistFromStore();
      if (getActiveUserId() === user && JSON.stringify(ulHist) !== JSON.stringify(rows)) {
        ulHist = rows;
        rUlHist();
      }
    },
    monitor: reason => configuration('monitor', ['regions','ssh_hosts','ssh_folders'], rMonMchList, reason),
    nodeboard: async reason => {
      return Promise.all([
        configuration('nodeboard',['nodeboard_groups'],()=>rNodeBoard(true),reason),
        nodeBoardRefresh(reason==='manual'),
      ]);
    },
    monitoralerts: reason => reason === 'manual' && typeof acRefreshView === 'function'
      ? acRefreshView() : workspaceRefreshRuntime(false),
    nodemon: () => monRtRefreshAll(false),
    dkops: reason => dkOpsRefresh(reason === 'manual'),
    servers: reason => window.refreshServers?.(reason),
    swarm: () => window.swarmFleetActive?.() ? window.renderSwarmFleet?.() : swOpsState.region ? swOpsRefreshBtn() : undefined,
    opsmon: () => workspaceRefreshRuntime(false),
    notify: async reason => {
      await configuration('notify',['ops_monitor'],rNotify,reason);
      if (document.getElementById('opsmon-notify-log-list')?.getClientRects().length) await opsmonRefreshNotifyLogs();
    },
  });

  ui.bindActions([
    'savUsr','delUsr','savRole','delRole','savGroup','delGroup','saveMyOciProfile','saveUserPasswordChange',
    'savRgn','delRgn','savMch','delMch','savCfg','savUlCfg','savSshHostQuick','savSshFolderQuick',
    'basBatchApplyOrRenew','delSess','delSessFromDetail','basDeleteRequestRecords','refreshSessions',
    'msSaveChange','msDeleteChange','msOpenDetail','msSave','msDelete','msRun','msSync','msSyncAll','msPush','msRelink',
    'opsmonCheckSsl','opsmonCheckSslOne',
    'deleteDepHist','depHistBatchDel','cancelDepHist','depHistCheckRollout',
    'ulHistDelFile','ulHistDelBatch','ulHistBatchDel','fuHistBatchDel','moUploadBrowserFiles','moRefresh',
    'moDeleteFile','moDeleteFolder','moBatchDelete','moMkdir','opsmonDeleteTemplate','opsmonSaveTemplate',
    'monDeleteSshFolderQuick','monDeleteSshHostQuick','monDeleteBastionMachine','monFsDeleteSel','monFsMkdir',
    'monitorAlertsSaveGroup','monitorAlertsDeleteGroup','monitorAlertsSaveRule','monitorAlertsDeleteRule',
    'monitorAlertsEditRecordNote','monitorAlertsDeleteRecord','opsmonClearNotifyLogs','deleteLocalLogEntry',
    'scriptRefresh','msRefresh','rLogs','searchLogFiles','xferPollOnce','workspaceRefreshRuntime',
    'monConnectMach','monConnectDirect','basToggleAutoSync','basToggleAutoConfirm','basSetAutoSyncMode','basSetAutoSyncInterval',
  ]);

  const affectedLists = {
    save_config:['dashboard','users','config','bastion','monitor','upload'],
    save_ssh_machine_credential:['config','monitor'],
    save_ssh_host_credential:['config','monitor'],
    save_user_prefs:['notify','opsmon'], change_user_password:['users'],
    save_node_monitor:['monitoralerts'], save_sessions:['bastion'],
    delete_bastion_session:['bastion'], cleanup_expired_bastion_sessions:['bastion'],
    sync_bastion_sessions:['bastion'], confirm_bastion_session:['bastion'],
    save_upload_history:['upload'], save_minio_xfer_history:['upload'],
    minio_mkdir:['upload'], minio_delete_objects:['upload'], minio_delete:['upload'],
    deploy:['deploy'], cancel_deploy:['deploy'], delete_deploy_history:['deploy'],
    save_milestone_change:['milestones'], delete_milestone_change:['milestones'], pull_milestone_snapshot:['milestones'],
    send_ops_notify:['notify'], clear_ops_notify_logs:['notify'], delete_local_log:['logs'], clear_logs:['logs'],
    scheduler_run_job:['scheduler'],
  };
  ui.mutation = method => {
    const pages = affectedLists[method];
    if (pages) ui.invalidate(pages);
  };
})();
