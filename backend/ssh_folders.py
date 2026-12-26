"""Validation shared by the SSH folder quick-add paths."""


def add_folder(terminal, value):
    if not isinstance(value, str) or not value.strip():
        raise ValueError('文件夹名称不能为空')
    name = value.strip()
    if name in ('未分组', '__ungrouped__'):
        raise ValueError('文件夹名称不可使用保留名称')
    folders = list(terminal.get('ssh_folders') or [])
    if any(isinstance(folder, str) and folder.strip() == name for folder in folders):
        raise ValueError('文件夹已存在')
    if any(isinstance(host, dict) and str(host.get('folder') or '').strip() == name
           for host in terminal.get('ssh_hosts') or []):
        raise ValueError('文件夹已存在')
    return [*folders, name]
