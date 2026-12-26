"""Isolated Bastion workflow checks; all OCI clients and caches are fake."""
import copy
import threading
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch

from bastion_workflow import BastionRequestHistory, BastionCandidateDismissals, find_reusable_session, validate_remote_session, merge_session_choice, merge_confirmation_candidates
from bastion_sessions import discover_sessions
from main import AppAPI


class BastionWorkflowTests(unittest.TestCase):
    def fixture(self):
        user = {'id': 'alice', 'user_ocid': 'oci-alice', 'enabled': True, 'role_id': 'ops'}
        machine = {'role': 'manager', 'machine_ocid': 'machine', 'ip': '10.0.1.10', 'visibility': 'public'}
        cfg = {'users': [user], 'regions': {'AP': {'bastion_ocid': 'bas', 'key_file': 'fake', 'machines': [machine]}}}
        remote = NS(id='session', bastion_id='bas', lifecycle_state='ACTIVE',
                    time_created=datetime.now(timezone.utc)-timedelta(minutes=10), session_ttl_in_seconds=3600,
                    key_details=NS(public_key_content='ssh-rsa AAA'), ssh_metadata={'command': 'not-in-candidates'},
                    target_resource_details=NS(target_resource_id='machine', session_type='MANAGED_SSH', target_resource_operating_system_user_name='ubuntu', target_resource_port=22, target_resource_private_ip_address='10.0.1.10'))
        client = NS(get_session=Mock(return_value=NS(data=remote)), list_sessions=Mock(return_value=NS(data=[remote])), get_bastion=Mock(return_value=NS(data=NS(compartment_id='comp'))))
        manager = NS(_pub_key=lambda *_: 'ssh-rsa AAA local-comment', _resolve_oci_region=lambda *_: 'region',
                     _create_bastion_client=lambda *_,**kw: (client, 'fake'), _short_error=str)
        return cfg, user, machine, remote, client, manager

    def test_known_session_reuse_is_one_remote_read_without_listing_or_audit(self):
        cfg, user, machine, remote, client, manager = self.fixture()
        cached = [{'region': 'AP', 'role': 'manager', 'owner_user_id': 'alice', 'session_ocid': 'session', 'expire_time': (datetime.now(timezone.utc)+timedelta(minutes=30)).isoformat()}]
        row = find_reusable_session(NS(), manager, cfg, 'AP', 'manager', user, cached)
        self.assertEqual(row['session_ocid'], 'session')
        client.get_session.assert_called_once_with('session')
        client.list_sessions.assert_not_called()

    def test_ambiguous_create_recovery_requires_ownership_for_the_exact_request(self):
        cfg, user, _, remote, client, manager = self.fixture()
        api = AppAPI.__new__(AppAPI)
        api._bastion_mgr = manager
        started = datetime.now(timezone.utc)
        remote.display_name = 'cdp-AP-manager-alice-attempt'
        remote.time_created = started
        client.base_client = NS(config={'user': 'oci-alice'})
        evidence = {'display_name': remote.display_name}
        with patch('bastion_sessions._owned_audit_ids', return_value=set()) as audit:
            row, error = api._reconcile_bastion_request_session(cfg, user, 'AP', 'manager', started, evidence)
            self.assertIsNone(row)
            self.assertIn('本人', error)
            audit.assert_called_once()
            client.get_session.assert_not_called()
        self.assertEqual(client.list_sessions.call_args.kwargs['display_name'], remote.display_name)
        with patch('bastion_sessions._owned_audit_ids', return_value={remote.id}):
            row, error = api._reconcile_bastion_request_session(cfg, user, 'AP', 'manager', started, evidence)
            self.assertEqual((row['id'], error), (remote.id, ''))

    def test_acknowledged_create_recovers_by_id_without_listing_other_sessions(self):
        cfg, user, _, remote, client, manager = self.fixture()
        api = AppAPI.__new__(AppAPI)
        api._bastion_mgr = manager
        started = datetime.now(timezone.utc)
        remote.display_name = 'cdp-AP-manager-alice-attempt'
        remote.time_created = started
        client.base_client = NS(config={'user': 'oci-alice'})
        row, error = api._reconcile_bastion_request_session(
            cfg, user, 'AP', 'manager', started, {'display_name': remote.display_name, 'session_id': remote.id})
        self.assertEqual((row['id'], error), (remote.id, ''))
        client.list_sessions.assert_not_called()
        client.base_client.config = {'user': 'oci-bob'}
        row, error = api._reconcile_bastion_request_session(
            cfg, user, 'AP', 'manager', started, {'display_name': remote.display_name, 'session_id': remote.id})
        self.assertIsNone(row)
        self.assertIn('身份', error)

    def test_request_status_returns_only_the_matching_owners_completed_session(self):
        api = AppAPI.__new__(AppAPI)
        api._bastion_inflight_lock = threading.Lock()
        api._bastion_inflight = {}
        api._bastion_can_access_machine = Mock(return_value=True)
        rid = 'bas_' + '4' * 32
        entry = {'id': rid, 'user_id': 'alice', 'region': 'AP', 'role': 'manager',
                 'status': 'created', 'session_id': 'session'}
        session = {'session_ocid': 'session', 'region': 'AP', 'role': 'manager',
                   'expire_time': (datetime.now(timezone.utc)+timedelta(hours=1)).isoformat(),
                   'lifecycle_state': 'ACTIVE', 'local_request_id': rid, 'local_applied_by_id': 'alice'}
        api._bastion_history = NS(load=lambda *_: [entry])
        api._sess_cache = NS(load=lambda *_: [session])
        result = api.get_bastion_request_result(rid, 'alice', base_cfg={})
        self.assertEqual(result['status'], 'done')
        self.assertEqual(result['result']['session'], session)
        self.assertEqual(api.get_bastion_request_result(rid, 'bob', base_cfg={})['status'], 'missing')
        session['local_applied_by_id'] = 'bob'
        self.assertTrue(api.get_bastion_request_result(rid, 'alice', base_cfg={})['result']['unconfirmed'])

    def test_unknown_reuse_discovery_is_limited_to_the_selected_machine(self):
        cfg, user, machine, remote, client, manager = self.fixture()
        with patch('bastion_sessions.discover_sessions', return_value={'sessions': []}) as discover:
            self.assertIsNone(find_reusable_session(NS(), manager, cfg, 'AP', 'manager', user, []))
        self.assertEqual(discover.call_args.kwargs['machine_role'], 'manager')
        self.assertFalse(discover.call_args.kwargs['include_unverified'])
        self.assertEqual(discover.call_args.kwargs['client_context'], (client,'fake'))
        self.assertIn('deadline', discover.call_args.kwargs)

    def test_manual_candidates_are_not_imported_and_exclude_ssh_commands(self):
        cfg, user, machine, remote, client, manager = self.fixture()
        sdk = NS(pagination=NS(list_call_get_all_results=lambda method,*a,**kw:method(*a,**kw)))
        with patch('bastion_sessions._owned_audit_ids', return_value=set()):
            result = discover_sessions(sdk, manager, cfg, 'AP', user, [])
        self.assertEqual(result['sessions'], [])
        candidate = result['unverified_candidates'][0]
        self.assertTrue(candidate['can_confirm'])
        self.assertNotIn('owner_user_id', candidate)
        self.assertNotIn('ssh_command', candidate)
        self.assertNotIn('not-in-candidates', str(candidate))

    def test_other_local_user_session_is_synced_without_manual_confirmation(self):
        cfg, user, machine, remote, client, manager = self.fixture()
        sdk = NS(pagination=NS(list_call_get_all_results=lambda method,*a,**kw:method(*a,**kw)))
        local = [{'session_ocid':'session','region':'AP','role':'manager','ownership_verified':'created',
                  'local_request_id':'bas_bob_1','local_applied_by_id':'bob','local_applied_by':'bbb'}]
        with patch('bastion_sessions._owned_audit_ids', side_effect=AssertionError('local sessions do not need audit')):
            result = discover_sessions(sdk, manager, cfg, 'AP', user, [], local_sessions=local)
        self.assertEqual(result['unverified_candidates'], [])
        self.assertEqual(len(result['sessions']), 1)
        row = result['sessions'][0]
        self.assertEqual(row['ownership_verified'], 'created')
        self.assertEqual(row['local_request_id'], 'bas_bob_1')
        self.assertEqual(row['local_applied_by_id'], 'bob')
        self.assertEqual(row['applied_by'], 'bbb')
        client.get_bastion.assert_not_called()

    def test_manual_validation_rejects_wrong_keys_bastions_targets_and_expiry(self):
        cfg, user, machine, remote, client, manager = self.fixture()
        self.assertEqual(validate_remote_session(manager,cfg,'AP',machine,user,remote,manual=True)['owner_user_id'],'alice')
        for field, value in [('bastion_id','another-bas'),('key_details',NS(public_key_content='ssh-rsa BBB')),('session_ttl_in_seconds',60)]:
            changed=copy.deepcopy(remote);setattr(changed,field,value)
            with self.assertRaises(ValueError): validate_remote_session(manager,cfg,'AP',machine,user,changed,manual=True)
        changed=copy.deepcopy(remote);changed.target_resource_details.target_resource_id='another-machine'
        with self.assertRaises(ValueError): validate_remote_session(manager,cfg,'AP',machine,user,changed,manual=True)
        expired=copy.deepcopy(remote);expired.session_ttl_in_seconds=60
        self.assertLess(datetime.fromisoformat(validate_remote_session(manager,cfg,'AP',machine,user,expired,manual=True,allow_expired=True)['expire_time']),datetime.now(timezone.utc))

    def test_manual_import_requires_attestation_and_refetches_current_remote_state(self):
        cfg, user, machine, remote, client, manager = self.fixture()
        rows=[];api=AppAPI.__new__(AppAPI);api._cfg_mgr=NS(load=lambda:cfg);api._bastion_mgr=manager;api._L=Mock();api._bastion_sync_cache={}
        api._bastion_confirmation_candidates={'alice':[{'id':'session','region':'AP','role':'manager','can_confirm':True}]}
        def update(c,u,change): rows[:]=change(rows);return copy.deepcopy(rows)
        api._sess_cache=NS(update=update)
        self.assertFalse(api.confirm_bastion_session('AP','session','alice',False)['ok'])
        client.get_session.assert_not_called()
        with patch('main.apply_oci_network_env',return_value={}),patch('main.restore_oci_network_env'):
            result=api.confirm_bastion_session('AP','session','alice',True)
        self.assertTrue(result['ok']);self.assertEqual(rows[0]['ownership_verified'],'manual')
        self.assertEqual(rows[0]['expire_time'],(remote.time_created+timedelta(seconds=3600)).isoformat())
        self.assertEqual(api._bastion_confirmation_candidates['alice'],[])

    def test_confirmed_candidate_is_available_without_replacing_an_active_pin(self):
        cfg,user,machine,remote,client,manager=self.fixture()
        rows=[{'id':'pinned','session_ocid':'pinned','region':'AP','role':'manager',
               'preferred_for_machine':True,'expire_time':(datetime.now(timezone.utc)+timedelta(minutes=5)).isoformat()}]
        api=AppAPI.__new__(AppAPI);api._cfg_mgr=NS(load=lambda:cfg);api._bastion_mgr=manager;api._L=Mock();api._bastion_sync_cache={}
        api._bastion_confirmation_candidates={'alice':[{'id':'session','region':'AP','role':'manager','can_confirm':True}]}
        def update(config,uid,change):
            rows[:]=change(rows)
            return copy.deepcopy(rows)
        api._sess_cache=NS(update=update)
        with patch('main.apply_oci_network_env',return_value={}),patch('main.restore_oci_network_env'):
            result=api.confirm_bastion_session('AP','session','alice',True)
        self.assertTrue(result['ok'],result.get('error'))
        self.assertEqual([row['id'] for row in rows if row.get('preferred_for_machine')],['pinned'])
        self.assertEqual(result['session']['id'],'session')
        self.assertFalse(result['session'].get('preferred_for_machine'))

    def test_manual_import_rejects_session_that_expired_after_discovery(self):
        cfg,user,machine,remote,client,manager=self.fixture();remote.session_ttl_in_seconds=60
        live={'id':'live','session_ocid':'live','region':'AP','role':'manager','preferred_for_machine':True,
              'expire_time':(datetime.now(timezone.utc)+timedelta(hours=1)).isoformat()}
        rows=[live];api=AppAPI.__new__(AppAPI);api._cfg_mgr=NS(load=lambda:cfg);api._bastion_mgr=manager;api._L=Mock();api._bastion_sync_cache={}
        api._bastion_confirmation_candidates={'alice':[{'id':'session','region':'AP','role':'manager','can_confirm':True,'expired':True}]}
        def update(c,u,change): rows[:]=change(rows);return copy.deepcopy(rows)
        api._sess_cache=NS(update=update)
        with patch('main.apply_oci_network_env',return_value={}),patch('main.restore_oci_network_env'):
            result=api.confirm_bastion_session('AP','session','alice',True)
        self.assertFalse(result['ok']);self.assertIn('有效期已过',result['error'])
        self.assertEqual([r['id'] for r in rows if r.get('preferred_for_machine')],['live'])
        self.assertEqual([r['id'] for r in rows],['live'])
        self.assertFalse(api._bastion_confirmation_candidates['alice'][0]['can_confirm'])

    def test_direct_create_never_discovers_reuses_or_deletes_existing_sessions(self):
        api=AppAPI.__new__(AppAPI);api._L=Mock();rows=[{'id':'existing','region':'AP','role':'manager'}]
        session={'id':'new','bastion_session_id':'new','region':'AP','role':'manager','expire_time':(datetime.now(timezone.utc)+timedelta(hours=1)).isoformat()}
        api._bastion_mgr=NS(create=Mock(return_value={'ok':True,'session':session}),delete=Mock())
        api._sess_cache=NS(update=lambda cfg,uid,change:rows.__setitem__(slice(None),change(rows)))
        with patch('main.find_reusable_session',side_effect=AssertionError('direct create must not discover')):
            result=api._request_bastion_sync_body('AP','manager','alice',{'id':'alice'},'Alice',False,cfg={
                'users':[{'id':'alice','role_id':'ops','enabled':True}],
                'roles':[{'id':'ops','perms':[]}],
                'regions':{'AP':{'machines':[{'role':'manager','visibility':'public'}]}},
            },create_only=True)
        self.assertTrue(result['ok']);self.assertEqual({r['id'] for r in rows},{'existing','new'})
        created=next(r for r in rows if r['id']=='new')
        self.assertTrue(created['local_request_id'].startswith('bas_'));self.assertEqual(created['local_applied_by_id'],'alice')
        api._bastion_mgr.delete.assert_not_called()

    def test_local_registry_recovers_creator_and_request_id_from_history(self):
        api=AppAPI.__new__(AppAPI)
        api._sess_cache=NS(load=lambda cfg,uid:[{'session_ocid':'session','region':'NA','role':'worker1','ownership_verified':'cache'}] if uid=='bob' else [])
        api._bastion_history=NS(load=lambda cfg,uid:[{'id':'bas_bob_1','session_id':'session','region':'NA','role':'worker1','status':'created'}] if uid=='bob' else [])
        cfg={'users':[{'id':'alice','login':'aaa'},{'id':'bob','login':'bbb'}]}
        rows=api._local_bastion_session_registry(cfg)
        self.assertEqual(rows,[{'id':'session','session_ocid':'session','region':'NA','role':'worker1','ownership_verified':'created','local_request_id':'bas_bob_1','local_applied_by_id':'bob','local_applied_by':'bbb'}])

    def test_request_history_is_persisted_per_user_and_does_not_touch_sessions(self):
        with tempfile.TemporaryDirectory() as folder:
            history=BastionRequestHistory(NS(resolve_dir=lambda cfg,uid:str(Path(folder)/uid)))
            history.record({},'alice',{'id':'request-1','user_id':'alice','status':'created','mode':'create'})
            self.assertEqual(len(history.load({},'alice')),1);self.assertEqual(history.load({},'bob'),[])
            history.update({},'alice',lambda rows:[])
            self.assertEqual(history.load({},'alice'),[])


class BastionFastLookupTests(unittest.TestCase):
    fixture = BastionWorkflowTests.fixture
    def test_expired_summaries_are_not_offered_for_manual_import(self):
        cfg,user,machine,remote,client,manager=self.fixture()
        remote.session_ttl_in_seconds=60
        sdk=NS(pagination=NS(list_call_get_all_results=lambda f,*a,**kw:f(*a,**kw)))
        with patch('bastion_sessions._owned_audit_ids',side_effect=AssertionError('expired session must be skipped')):
            result=discover_sessions(sdk,manager,cfg,'AP',user,[])
        self.assertEqual(result['sessions'],[]);self.assertEqual(result['unverified_candidates'],[])
        client.get_session.assert_not_called();client.get_bastion.assert_not_called()
        self.assertEqual(client.list_sessions.call_args.kwargs['session_lifecycle_state'],'ACTIVE')

    def test_large_expired_history_is_filtered_without_detail_reads(self):
        cfg,user,machine,remote,client,manager=self.fixture()
        rows=[]
        for index in range(80):
            row=copy.deepcopy(remote);row.id=f'session-{index}';row.session_ttl_in_seconds=60
            row.display_name=f'Expired {index}';rows.append(row)
        client.list_sessions.return_value.data=rows
        manager._create_bastion_client=Mock(return_value=(client,'fake'))
        sdk=NS(pagination=NS(list_call_get_all_results=lambda f,*a,**kw:f(*a,**kw)))
        result=discover_sessions(sdk,manager,cfg,'AP',user,[])
        self.assertEqual(result['unverified_candidates'],[])
        client.get_session.assert_not_called();client.get_bastion.assert_not_called()
        self.assertEqual(client.list_sessions.call_args.kwargs['session_lifecycle_state'],'ACTIVE')
        self.assertEqual(manager._create_bastion_client.call_args.kwargs['timeout'],(3,6))

    def test_audit_permission_failure_is_reused_across_regions_in_one_sync(self):
        cfg,user,machine,remote,client,manager=self.fixture()
        sdk=NS(pagination=NS(list_call_get_all_results=lambda f,*a,**kw:f(*a,**kw)))
        denied=RuntimeError('NotAuthorizedOrNotFound');denied.status=403
        state={}
        with patch('bastion_sessions._owned_audit_ids',side_effect=denied) as audit:
            first=discover_sessions(sdk,manager,cfg,'AP',user,[],audit_state=state)
            second=discover_sessions(sdk,manager,cfg,'AP',user,[],audit_state=state)
        self.assertTrue(state['disabled']);self.assertEqual(audit.call_count,1)
        self.assertEqual(first['issues'][0]['code'],'audit_access')
        self.assertEqual(second['issues'][0]['code'],'audit_access_cached')
        self.assertEqual(len(second['unverified_candidates']),1)

    def test_target_probe_filters_other_machines_and_reuses_its_client(self):
        cfg,user,machine,remote,client,manager=self.fixture()
        other=copy.deepcopy(remote);other.id='other';other.target_resource_details.target_resource_id='other-machine'
        client.list_sessions.return_value.data=[other,remote]
        manager._create_bastion_client=Mock(return_value=(client,'fake'))
        with patch('bastion_sessions._owned_audit_ids',return_value={'session'}):
            row=find_reusable_session(NS(),manager,cfg,'AP','manager',user,[])
        self.assertEqual(row['session_ocid'],'session')
        manager._create_bastion_client.assert_called_once()
        self.assertEqual(manager._create_bastion_client.call_args.kwargs['timeout'],(3,5))
        client.get_session.assert_called_once_with('session')

    def test_unchanged_verified_key_reuses_cached_detail_without_get_session(self):
        from bastion_sessions import _key_fingerprint
        cfg,user,machine,remote,client,manager=self.fixture()
        cached=[{'id':'session','session_ocid':'session','region':'AP','role':'manager',
                 'ownership_verified':'created','ssh_command':'ssh cached',
                 'ssh_key_fingerprint':_key_fingerprint('ssh-rsa AAA comment'),
                 'expire_time':(datetime.now(timezone.utc)+timedelta(minutes=5)).isoformat()}]
        sdk=NS(pagination=NS(list_call_get_all_results=lambda f,*a,**kw:f(*a,**kw)))
        result=discover_sessions(sdk,manager,cfg,'AP',user,cached)
        self.assertEqual(result['sessions'][0]['ssh_command'],'ssh cached')
        self.assertEqual(result['sessions'][0]['expire_time'],(remote.time_created+timedelta(seconds=3600)).isoformat())
        client.get_session.assert_not_called();client.get_bastion.assert_not_called()

    def test_known_network_failure_is_reported_without_starting_another_create(self):
        cfg,user,machine,remote,client,manager=self.fixture()
        client.get_session.side_effect=TimeoutError('timeout')
        cached=[dict(region='AP',role='manager',owner_user_id='alice',session_ocid='session',expire_time=(datetime.now(timezone.utc)+timedelta(hours=1)).isoformat())]
        with self.assertRaisesRegex(RuntimeError,'检查未完成'):
            find_reusable_session(NS(),manager,cfg,'AP','manager',user,cached)
        client.list_sessions.assert_not_called()

    def test_manual_import_switches_current_session_without_removing_other_sessions(self):
        rows=[{'id':'old','region':'AP','role':'manager','preferred_for_machine':True}, {'id':'eu','region':'EU','role':'manager','preferred_for_machine':True}]
        result=merge_session_choice(rows,{'id':'new','region':'AP','role':'manager'})
        self.assertEqual([r['id'] for r in result],['old','eu','new'])
        self.assertEqual([r['id'] for r in result if r.get('preferred_for_machine')],['eu','new'])
        self.assertTrue(rows[0]['preferred_for_machine'])

    def test_region_sync_preserves_candidates_outside_successful_regions(self):
        rows=[{'id':'ap-old','region':'AP'},{'id':'eu','region':'EU'},{'id':'na','region':'NA'}]
        result=merge_confirmation_candidates(rows,[{'id':'ap-new','region':'AP'}],['AP'])
        self.assertEqual({r['id'] for r in result},{'ap-new','eu','na'})

    def test_apply_lookup_failure_does_not_turn_into_an_unrequested_new_session(self):
        api=AppAPI.__new__(AppAPI);api._sess_cache=NS(load=lambda *_:[]);api._bastion_mgr=NS(create=Mock());api._L=Mock()
        with patch('main.find_reusable_session',side_effect=TimeoutError('timeout')),patch('main.apply_oci_network_env',return_value={}),patch('main.restore_oci_network_env'):
            result=api._request_bastion_sync_body('AP','manager','alice',{'id':'alice'},'Alice',False,cfg={
                'users':[{'id':'alice','role_id':'ops','enabled':True}],
                'roles':[{'id':'ops','perms':[]}],
                'regions':{'AP':{'machines':[{'role':'manager','visibility':'public'}]}},
            })
        self.assertFalse(result['ok']);self.assertIn('直接申请',result['error']);api._bastion_mgr.create.assert_not_called()


    def test_fast_audit_stops_after_target_is_identified_and_disables_retry(self):
        import time
        from bastion_sessions import _owned_audit_ids
        event=NS(data=NS(event_name='CreateSession',identity=NS(principal_id='oci-alice'),resource_id='ocid1.bastionsession.target',response=NS(status='200')))
        audit=NS(list_events=Mock(return_value=NS(data=[event],headers={'opc-next-page':'more'})))
        factory=Mock(return_value=audit);no_retry=object()
        sdk=NS(audit=NS(AuditClient=factory),retry=NS(NoneRetryStrategy=lambda:no_retry))
        client=NS(base_client=NS(config={'user':'oci-alice'},signer=object()))
        owned=_owned_audit_ids(sdk,NS(),{'user_ocid':'oci-alice'},'region','comp',datetime.now(timezone.utc),client,deadline=time.monotonic()+8,wanted_ids={'ocid1.bastionsession.target'})
        self.assertEqual(owned,{'ocid1.bastionsession.target'});audit.list_events.assert_called_once()
        self.assertEqual(factory.call_args.kwargs['timeout'],(3,5))
        self.assertIs(audit.list_events.call_args.kwargs['retry_strategy'],no_retry)

    def test_expired_probe_budget_does_not_issue_list_requests(self):
        from bastion_sessions import _active_summaries
        client=NS(list_sessions=Mock())
        with patch('bastion_sessions.time.monotonic',return_value=10):
            self.assertEqual(_active_summaries(NS(),client,'bas',deadline=9),[])
        client.list_sessions.assert_not_called()

    def test_create_exception_finishes_request_history_instead_of_leaving_running(self):
        records=[];api=AppAPI.__new__(AppAPI);api._L=Mock()
        api._bastion_history=NS(record=lambda cfg,uid,row:records.append(copy.deepcopy(row)))
        api._bastion_mgr=NS(create=Mock(side_effect=RuntimeError('create error')))
        result=api._request_bastion_sync_body('AP','manager','alice',{'id':'alice'},'Alice',False,cfg={
            'users':[{'id':'alice','role_id':'ops','enabled':True}],
            'roles':[{'id':'ops','perms':[]}],
            'regions':{'AP':{'machines':[{'role':'manager','visibility':'public'}]}},
        },create_only=True)
        self.assertFalse(result['ok']);self.assertEqual(records[-1]['status'],'failed');self.assertIn('duration_ms',records[-1])


    def test_role_file_is_written_once_for_the_current_usable_session(self):
        from main import SessionCacheManager
        with tempfile.TemporaryDirectory() as directory:
            cache=SessionCacheManager();cache.resolve_dir=lambda *_:directory;cache._write_role_file=Mock()
            future=datetime.now(timezone.utc)+timedelta(hours=1)
            rows=[{'id':'manual','region':'AP','role':'manager','preferred_for_machine':True,'expire_time':future.isoformat()},
                  {'id':'long','region':'AP','role':'manager','expire_time':(future+timedelta(hours=1)).isoformat()},
                  {'id':'expired','region':'AP','role':'manager','preferred_for_machine':True,'expire_time':(future-timedelta(hours=3)).isoformat()}]
            cache.save({},rows,'alice');cache._write_role_file.assert_called_once()
            self.assertEqual(cache._write_role_file.call_args.args[1]['id'],'manual')
            self.assertEqual(len(cache.load({},'alice')),2)

    def test_invalid_session_stays_in_index_but_removes_ssh_role_cache(self):
        from main import SessionCacheManager
        with tempfile.TemporaryDirectory() as directory:
            stale=Path(directory,'ap_manager_ssh.json');stale.write_text('{}',encoding='utf-8')
            cache=SessionCacheManager();cache.resolve_dir=lambda *_:directory;cache._write_role_file=Mock()
            future=datetime.now(timezone.utc)+timedelta(hours=1)
            row={'id':'missing-remote','region':'AP','role':'manager','lifecycle_state':'INVALID',
                 'invalid_reason':'远程同步未匹配到该本地会话','expire_time':future.isoformat()}
            cache.save({},[row],'alice')
            cache._write_role_file.assert_not_called();self.assertFalse(stale.exists())
            self.assertEqual(cache.load({},'alice')[0]['lifecycle_state'],'INVALID')


class BastionCandidateCleanupTests(unittest.TestCase):
    fixture = BastionWorkflowTests.fixture

    def test_session_name_comes_from_oci_and_hidden_candidate_skips_detail_fetch(self):
        cfg,user,machine,remote,client,manager=self.fixture()
        remote.display_name='Imported OCI session'
        row=validate_remote_session(manager,cfg,'AP',machine,user,remote,manual=True)
        self.assertEqual(row['session_name'],'Imported OCI session')
        sdk=NS(pagination=NS(list_call_get_all_results=lambda method,*a,**kw:method(*a,**kw)))
        with patch('bastion_sessions._owned_audit_ids',return_value=set()):
            found=discover_sessions(sdk,manager,cfg,'AP',user,[],ignored_candidates={('AP','session')})
        self.assertEqual(found['unverified_candidates'],[])
        self.assertEqual(found['unverified_count'],0)
        client.get_session.assert_not_called()

    def test_hidden_candidate_ids_persist_by_user_without_session_data(self):
        with tempfile.TemporaryDirectory() as directory:
            store=BastionCandidateDismissals(NS(resolve_dir=lambda cfg,uid:str(Path(directory)/uid)))
            store.add({},'alice',[{'region':'AP','id':'remote-1','can_confirm':False,'ssh_command':'secret'}])
            self.assertEqual(store.load({},'alice'),{('AP','remote-1')})
            self.assertEqual(store.load({},'bob'),set())
            content=(Path(directory)/'alice'/'bastion_hidden_candidates.json').read_text(encoding='utf-8')
            self.assertNotIn('ssh_command',content)

    def test_clear_only_nonimportable_candidates_and_keep_cloud_sessions(self):
        cfg,user,machine,remote,client,manager=self.fixture()
        with tempfile.TemporaryDirectory() as directory:
            api=AppAPI.__new__(AppAPI)
            api._cfg_mgr=NS(load=lambda *args, **kwargs: cfg)
            api._bastion_discovery_lock=__import__('threading').RLock()
            api._bastion_user_locks={};api._bastion_user_locks_guard=threading.Lock()
            api._bastion_sync_cache={('alice','AP'):'cached'}
            api._bastion_confirmation_candidates={'alice':[
                {'region':'AP','role':'manager','id':'bad','can_confirm':False},
                {'region':'AP','role':'manager','id':'good','can_confirm':True},
                {'region':'AP','role':'private','id':'hidden','can_confirm':False},
            ]}
            api._bastion_dismissed=BastionCandidateDismissals(NS(resolve_dir=lambda cfg,uid:str(Path(directory)/uid)))
            result=api.dismiss_nonimportable_bastion_candidates('alice')
            self.assertTrue(result['ok']);self.assertEqual(result['cleared'],1)
            self.assertEqual([r['id'] for r in api.get_unverified_bastion_sessions('alice')['items']],['good'])
            self.assertEqual(api._bastion_sync_cache,{})
            self.assertEqual(api._bastion_dismissed.load(cfg,'alice'),{('AP','bad')})
            self.assertIn(('AP','hidden'), {(r['region'],r['id']) for r in api._bastion_confirmation_candidates['alice']})
            client.get_session.assert_not_called()


if __name__=='__main__': unittest.main()



