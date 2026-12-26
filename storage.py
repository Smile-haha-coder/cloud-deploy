# -*- coding: utf-8 -*-
"""CloudDeploy Pro — 本地 JSON 与 MySQL 存储抽象。

数据分层
========
【全局 Global】整机/租户共享（管理员维护）
  - regions / roles / users（账号目录）/ deploy / global 系统参数
  - 本地: bin/conf/config.json

【用户 User】跟登录账号走
  - profile: password / OCI identity / private-key reference
  - prefs: theme / terminal / ops_monitor / machine_creds / nodeboard / upload settings
  - 缓存: sessions / uploads / minio_xfers
  - 本地: bin/conf/users/{user_id}/profile.json + prefs.json + keys/
           bin/cache/users/{user_id}/*.json

MySQL 实现在 mysql_storage.py；Web 默认使用 MySQL，桌面默认使用本地。
切换、表结构、数据迁移和文件边界详见 STORAGE.md。
"""
from __future__ import annotations

import json
import os
import re
import threading
from abc import ABC, abstractmethod
from typing import Any, Optional

# 用户偏好（跟用户走，不进全局 config 主文档的权威源）
USER_PREF_KEYS = ('theme', 'terminal', 'ops_monitor', 'machine_creds', 'region_creds', 'nodeboard', 'upload_preferences',
                  'bastion_auto_sync', 'bastion_keepalive')
UPLOAD_USER_PREF_KEYS = ('presets', 'download_dir', 'download_ask_each')
# Login credentials and OCI API identity belong to an account, not the shared
# users directory in config.json. They are merged only into the trusted runtime
# config after loading.
USER_PROFILE_KEYS = ('password', 'user_ocid', 'tenancy_ocid', 'fingerprint', 'key_file')

# 仍放在全局 config.json 里、由管理员维护的键
GLOBAL_CFG_KEYS = (
    'regions', 'users', 'roles', 'global', 'upload', 'deploy',
)


def _safe_user_id(user_id: str) -> str:
    uid = str(user_id or '').strip() or '_anonymous'
    uid = re.sub(r'[^\w.\-@]', '_', uid)
    return uid[:120] or '_anonymous'


class StorageBackend(ABC):
    """统一存储接口：本地文件与 MySQL 共用。"""

    @abstractmethod
    def load_global_config(self) -> dict: ...

    @abstractmethod
    def save_global_config(self, data: dict) -> dict: ...

    @abstractmethod
    def load_user_prefs(self, user_id: str) -> dict: ...

    @abstractmethod
    def save_user_prefs(self, user_id: str, prefs: dict) -> dict: ...

    @abstractmethod
    def user_cache_dir(self, user_id: str, base_cache: str) -> str: ...

    def backend_name(self) -> str:
        return self.__class__.__name__


class LocalJsonStorage(StorageBackend):
    """默认后端：文件系统 JSON。"""

    def __init__(self, base_dir: str, conf_dir: str, config_path: str):
        self.base_dir = base_dir
        self.conf_dir = conf_dir
        self.config_path = config_path
        self.users_dir = os.path.join(conf_dir, 'users')
        self._lock = threading.RLock()
        os.makedirs(self.users_dir, exist_ok=True)

    def load_global_config(self) -> dict:
        with self._lock:
            if not os.path.isfile(self.config_path):
                return {}
            try:
                with open(self.config_path, 'r', encoding='utf-8') as f:
                    data = json.load(f)
                return data if isinstance(data, dict) else {}
            except Exception:
                return {}

    def save_global_config(self, data: dict) -> dict:
        with self._lock:
            os.makedirs(os.path.dirname(self.config_path), exist_ok=True)
            # 用户偏好只以 users/{id}/prefs.json 为权威源；全局文件不留
            # 最近一次登录用户的副本，避免其他用户/匿名流程把它写回。
            doc = {k: v for k, v in dict(data or {}).items()
                   if k not in USER_PREF_KEYS}
            upload = doc.get('upload')
            if isinstance(upload, dict):
                upload = dict(upload)
                for key in UPLOAD_USER_PREF_KEYS:
                    upload.pop(key, None)
                doc['upload'] = upload
            users = doc.get('users')
            if isinstance(users, list):
                clean_users = []
                for row in users:
                    if not isinstance(row, dict):
                        clean_users.append(row)
                        continue
                    row = dict(row)
                    for key in USER_PROFILE_KEYS:
                        row.pop(key, None)
                    clean_users.append(row)
                doc['users'] = clean_users
            with open(self.config_path, 'w', encoding='utf-8') as f:
                json.dump(doc, f, ensure_ascii=False, indent=2)
            return {'ok': True, 'path': self.config_path, 'backend': 'local'}

    def _profile_path(self, user_id: str) -> str:
        d = os.path.join(self.users_dir, _safe_user_id(user_id))
        os.makedirs(d, exist_ok=True)
        try:
            os.chmod(d, 0o700)
        except OSError:
            pass
        return os.path.join(d, 'profile.json')

    def load_user_profile(self, user_id: str) -> dict:
        if not str(user_id or '').strip():
            return {}
        with self._lock:
            path = self._profile_path(user_id)
            if not os.path.isfile(path):
                return {}
            try:
                with open(path, 'r', encoding='utf-8') as f:
                    data = json.load(f)
                if not isinstance(data, dict):
                    return {}
                return {key: data[key] for key in USER_PROFILE_KEYS if key in data}
            except Exception:
                return {}

    def save_user_profile(self, user_id: str, profile: dict) -> dict:
        uid = str(user_id or '').strip()
        if not uid:
            return {'ok': False, 'error': 'user_id required'}
        with self._lock:
            path = self._profile_path(uid)
            doc = self.load_user_profile(uid)
            for key in USER_PROFILE_KEYS:
                if key in (profile or {}):
                    doc[key] = profile[key]
            doc['_meta'] = {
                'user_id': _safe_user_id(uid),
                'storage': 'local',
                'schema': 1,
            }
            temp_path = path + '.tmp'
            with open(temp_path, 'w', encoding='utf-8') as f:
                json.dump(doc, f, ensure_ascii=False, indent=2)
            os.replace(temp_path, path)
            try:
                os.chmod(path, 0o600)
            except OSError:
                pass
            return {'ok': True, 'path': path, 'backend': 'local'}

    def _prefs_path(self, user_id: str) -> str:
        d = os.path.join(self.users_dir, _safe_user_id(user_id))
        os.makedirs(d, exist_ok=True)
        try:
            os.chmod(d, 0o700)
        except OSError:
            pass
        return os.path.join(d, 'prefs.json')

    def load_user_prefs(self, user_id: str) -> dict:
        with self._lock:
            path = self._prefs_path(user_id)
            if not os.path.isfile(path):
                return {}
            try:
                with open(path, 'r', encoding='utf-8') as f:
                    data = json.load(f)
                return data if isinstance(data, dict) else {}
            except Exception:
                return {}

    def save_user_prefs(self, user_id: str, prefs: dict) -> dict:
        with self._lock:
            path = self._prefs_path(user_id)
            doc = {k: (prefs or {}).get(k) for k in USER_PREF_KEYS if k in (prefs or {})}
            # 允许额外扩展字段
            for k, v in (prefs or {}).items():
                if k not in doc:
                    doc[k] = v
            doc['_meta'] = {
                'user_id': _safe_user_id(user_id),
                'storage': 'local',
                'schema': 1,
            }
            with open(path, 'w', encoding='utf-8') as f:
                json.dump(doc, f, ensure_ascii=False, indent=2)
            try:
                os.chmod(path, 0o600)
            except OSError:
                pass
            return {'ok': True, 'path': path, 'backend': 'local'}

    def add_ssh_folder(self, user_id, name):
        from backend.ssh_folders import add_folder
        with self._lock:
            prefs = self.load_user_prefs(user_id)
            terminal = dict(prefs.get('terminal') or {})
            try:
                folders = add_folder(terminal, name)
            except ValueError as exc:
                return {'ok': False, 'error': str(exc)}
            terminal['ssh_folders'] = folders
            prefs['terminal'] = terminal
            result = self.save_user_prefs(user_id, prefs)
            return {**result, 'ssh_folders': folders}

    def _legacy_unassigned_prefs_path(self) -> str:
        directory = os.path.join(self.conf_dir, 'legacy_unassigned')
        os.makedirs(directory, exist_ok=True)
        try:
            os.chmod(directory, 0o700)
        except OSError:
            pass
        return os.path.join(directory, 'prefs.json')

    def load_legacy_unassigned_prefs(self) -> dict:
        """Recovery copy for old shared preferences whose owner is unknown.

        Keep this outside ``users/`` so a real account cannot accidentally
        inherit a synthetic migration user's preferences.
        """
        with self._lock:
            path = self._legacy_unassigned_prefs_path()
            if not os.path.isfile(path):
                return {}
            try:
                with open(path, 'r', encoding='utf-8') as f:
                    data = json.load(f)
                return data if isinstance(data, dict) else {}
            except (OSError, ValueError, TypeError):
                return {}

    def save_legacy_unassigned_prefs(self, prefs: dict) -> dict:
        with self._lock:
            path = self._legacy_unassigned_prefs_path()
            if os.path.isfile(path):
                return {'ok': True, 'path': path, 'existing': True}
            doc = dict(prefs or {})
            doc['_meta'] = {'storage': 'legacy_unassigned', 'schema': 1}
            temp_path = path + '.tmp'
            with open(temp_path, 'w', encoding='utf-8') as f:
                json.dump(doc, f, ensure_ascii=False, indent=2)
            os.replace(temp_path, path)
            try:
                os.chmod(path, 0o600)
            except OSError:
                pass
            return {'ok': True, 'path': path}

    def user_cache_dir(self, user_id: str, base_cache: str) -> str:
        d = os.path.join(base_cache, 'users', _safe_user_id(user_id))
        os.makedirs(d, exist_ok=True)
        return os.path.normpath(d)


_STORAGE: Optional[StorageBackend] = None


def get_storage(base_dir: str = None, conf_dir: str = None, config_path: str = None) -> StorageBackend:
    global _STORAGE
    if _STORAGE is not None:
        return _STORAGE
    mode = (os.environ.get('CDP_STORAGE') or 'local').strip().lower()
    if mode == 'mysql':
        from mysql_storage import MySQLStorage
        dsn = os.environ.get('CDP_MYSQL_DSN') or ''
        _STORAGE = MySQLStorage(dsn)
        return _STORAGE
    if mode != 'local':
        raise ValueError('CDP_STORAGE 只支持 mysql 或 local')
    if not base_dir or not conf_dir or not config_path:
        raise RuntimeError('LocalJsonStorage 需要 base_dir/conf_dir/config_path')
    _STORAGE = LocalJsonStorage(base_dir, conf_dir, config_path)
    return _STORAGE


def extract_user_prefs(cfg: dict) -> dict:
    cfg = cfg or {}
    out = {k: cfg[k] for k in USER_PREF_KEYS if k in cfg and k != 'upload_preferences'}
    upload = cfg.get('upload') if isinstance(cfg.get('upload'), dict) else {}
    personal_upload = {
        key: upload[key] for key in UPLOAD_USER_PREF_KEYS if key in upload
    }
    if isinstance(cfg.get('upload_preferences'), dict):
        personal_upload.update(cfg['upload_preferences'])
    if personal_upload:
        out['upload_preferences'] = personal_upload
    return out


def merge_user_prefs_into_cfg(cfg: dict, prefs: dict) -> dict:
    """把用户偏好覆盖到运行时 CFG（全局仍保留默认模板）。"""
    out = dict(cfg or {})
    prefs = prefs or {}
    for k in USER_PREF_KEYS:
        if k == 'upload_preferences' and isinstance(prefs.get(k), dict):
            upload = dict(out.get('upload') or {})
            upload.update({name: val for name, val in prefs[k].items()
                           if name in UPLOAD_USER_PREF_KEYS})
            out['upload'] = upload
        elif k in prefs and prefs[k] is not None:
            out[k] = prefs[k]
    # Only standalone SSH regions accept a user's login defaults.
    personal = prefs.get('region_creds')
    if isinstance(personal, dict) and isinstance(out.get('regions'), dict):
        regions = dict(out['regions'])
        for code, cred in personal.items():
            if code not in regions or not isinstance(regions[code], dict) or not isinstance(cred, dict):
                continue
            region = dict(regions[code])
            if str(region.get('type') or region.get('region_type') or '').lower() not in ('ssh', 'direct'):
                continue
            for field in ('key_file', 'ssh_user'):
                if str(cred.get(field) or '').strip():
                    region[field] = cred[field]
            regions[code] = region
        out['regions'] = regions
    return out


def migrate_legacy_prefs_to_user(storage: LocalJsonStorage, user_id: str, cfg: dict) -> bool:
    """若用户尚无 prefs，从全局 config 拷贝一份作为起步。"""
    if not user_id:
        return False
    prefs = extract_user_prefs(cfg)
    if not prefs:
        return False
    existing = storage.load_user_prefs(user_id)
    if any(key != '_meta' for key in existing):
        return False
    result = storage.save_user_prefs(user_id, prefs)
    return not (isinstance(result, dict) and result.get('ok') is False)


def migrate_legacy_config_prefs(storage: LocalJsonStorage, cfg: dict) -> tuple[dict, str, bool]:
    """Move old root-level personal settings into the proven account, if any.

    Older releases stored preferences next to shared configuration. The old
    ``global.active_user_id`` is the only reliable ownership signal; when it
    does not resolve uniquely, preserve the data outside all account folders.
    The returned config is always stripped of legacy personal preference keys.
    """
    source = dict(cfg or {})
    prefs = extract_user_prefs(source)
    owner_ref = str(((source.get('global') or {}).get('active_user_id') or '')).strip()
    users = [row for row in (source.get('users') or []) if isinstance(row, dict)]
    owner_matches = [
        row for row in users
        if owner_ref and owner_ref in {
            str(row.get('id') or '').strip(),
            str(row.get('login') or '').strip(),
            str(row.get('name') or '').strip(),
        }
    ]
    owner_uid = ''
    if len(owner_matches) == 1:
        owner_uid = str(owner_matches[0].get('id') or '').strip()

    safe_to_remove = not prefs
    if prefs:
        if owner_uid:
            migrated = migrate_legacy_prefs_to_user(storage, owner_uid, source)
            existing = storage.load_user_prefs(owner_uid)
            safe_to_remove = migrated or any(k != '_meta' for k in existing)
            # Preserve a stale shared copy for recovery if a newer per-user
            # preference file already existed and therefore remained authority.
            if not migrated and safe_to_remove:
                save_unassigned = getattr(storage, 'save_legacy_unassigned_prefs', None)
                if callable(save_unassigned):
                    result = save_unassigned(prefs)
                    safe_to_remove = not (isinstance(result, dict) and result.get('ok') is False)
            elif not safe_to_remove:
                # Keep the old config intact so a transient write failure can
                # be retried on the next startup.
                save_unassigned = getattr(storage, 'save_legacy_unassigned_prefs', None)
                if callable(save_unassigned):
                    save_unassigned(prefs)
        else:
            save_unassigned = getattr(storage, 'save_legacy_unassigned_prefs', None)
            if callable(save_unassigned):
                result = save_unassigned(prefs)
                safe_to_remove = not (isinstance(result, dict) and result.get('ok') is False)

    if not safe_to_remove:
        return source, owner_uid, False

    cleaned = dict(source)
    for key in USER_PREF_KEYS:
        cleaned.pop(key, None)
    upload = cleaned.get('upload')
    if isinstance(upload, dict):
        upload = dict(upload)
        for key in UPLOAD_USER_PREF_KEYS:
            upload.pop(key, None)
        cleaned['upload'] = upload
    if owner_uid or (owner_ref and prefs):
        global_cfg = dict(cleaned.get('global') or {})
        if owner_uid:
            global_cfg['active_user_id'] = owner_uid
        else:
            global_cfg.pop('active_user_id', None)
        cleaned['global'] = global_cfg
    return cleaned, owner_uid, bool(prefs)


def migrate_legacy_cache_to_user(base_cache: str, user_id: str, filenames: list,
                                 legacy_owner_user_id: str = '') -> bool:
    """Copy legacy root indexes only when their original account is proven."""
    owner_uid = str(user_id or '').strip()
    if not owner_uid or owner_uid != str(legacy_owner_user_id or '').strip():
        return False
    dest_dir = os.path.join(base_cache, 'users', _safe_user_id(owner_uid))
    os.makedirs(dest_dir, exist_ok=True)
    list_keys = {
        'sessions.json': ('sessions',),
        'uploads.json': ('uploads',),
        'minio_xfers.json': ('transfers', 'xfers'),
    }
    for name in filenames:
        src = os.path.join(base_cache, name)
        dst = os.path.join(dest_dir, name)
        if os.path.isfile(src) and not os.path.isfile(dst):
            try:
                with open(src, 'r', encoding='utf-8') as f:
                    data = json.load(f)
                wrapped_key = next((key for key in list_keys.get(name, ())
                                    if isinstance(data, dict) and isinstance(data.get(key), list)), '')
                rows = data if isinstance(data, list) else (data.get(wrapped_key) if wrapped_key else None)
                if not isinstance(rows, list):
                    continue
                filtered = []
                for row in rows:
                    if not isinstance(row, dict):
                        continue
                    declared_owner = next((str(row.get(key) or '').strip()
                                           for key in ('owner_user_id', 'applied_by_id', 'user_id')
                                           if str(row.get(key) or '').strip()), '')
                    if declared_owner and declared_owner != owner_uid:
                        continue
                    converted = dict(row)
                    if not str(converted.get('owner_user_id') or '').strip():
                        converted['owner_user_id'] = owner_uid
                    filtered.append(converted)
                converted_data = ({**data, wrapped_key: filtered}
                                  if wrapped_key else filtered)
                temp = dst + '.tmp'
                with open(temp, 'w', encoding='utf-8') as f:
                    json.dump(converted_data, f, ensure_ascii=False, indent=2)
                os.replace(temp, dst)
            except (OSError, ValueError, TypeError):
                pass
    return True
