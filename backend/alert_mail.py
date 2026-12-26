"""Responsive notification fragments. Only data from the triggering snapshot is used."""

from html import escape
from datetime import datetime, timedelta, timezone
import base64
import uuid
import logging
import math
import re

from backend.alert_history import container_matches_service, container_running, process_rows
from backend.cpu_evidence import cpu_sample_note


def text(value):
    return escape(str(value if value not in (None, "") else "—")[:320])


def usage(value, meter=False):
    label = text(value)
    if not re.fullmatch(r"[0-9]+(?:\.[0-9]+)?%", label):
        return label
    pct = float(label[:-1])
    color = "#ba253b" if pct >= 90 else "#ae5908" if pct >= 70 else "#206abb"
    track = (
        (
            f'<span class="cd-meter" style="display:inline-block;width:48%;background:#e5ecf6;border-radius:5px;'
            f'margin-right:7px;vertical-align:middle"><span style="display:block;background:{color};height:7px;'
            f'border-radius:5px;width:{min(100,pct):g}%"></span></span>'
        )
        if meter
        else ""
    )
    return f'{track}<b style="color:{color};font-weight:600;font-variant-numeric:tabular-nums">{label}</b>'


def _percent_number(value):
    try:
        number = float(str(value).strip().rstrip("%"))
        return number if math.isfinite(number) and number >= 0 else -1
    except (ValueError, TypeError, OverflowError):
        return -1


def _diagnostic_text(value):
    """Avoid including credentials in email even if a collector missed a line."""
    if re.search(r"(?i)password|passwd|token|secret|authorization|api[_-]?key|bearer|://[^ ]+@|[?&][a-z0-9_-]+=", str(value)):
        return "[REDACTED]"
    return value


def _fields_html(fields):
    """Render short, labeled facts with email-compatible table cells."""
    cells = []
    for label, value in fields:
        if value in (None, ""):
            continue
        cells.append(
            '<td style="padding:7px 12px 7px 0;vertical-align:top;word-break:break-word;'
            'border-bottom:1px solid #e5e7eb">'
            f'<div style="color:#64748b;font-size:12px">{text(label)}</div>'
            f'<div style="color:#1f2937;font-size:14px;font-weight:600">{text(value)}</div></td>'
        )
    return ('<table width="100%" style="border-collapse:collapse;table-layout:fixed"><tr>'
            + "".join(cells) + '</tr></table>') if cells else ""


def incident_html(scheduler, hit):
    """Show the triggering object separately, including stopped containers."""
    evidence = hit.get("_service_evidence") or hit.get("service_evidence") or {}
    if not evidence and isinstance(hit.get("_snapshot"), dict):
        evidence = hit["_snapshot"].get("service_evidence") or {}
    if not isinstance(evidence, dict):
        evidence = {}
    kind = hit.get("kind") or evidence.get("kind")
    if kind not in ("docker_service", "swarm_restart"):
        return ""
    service = hit.get("service") or evidence.get("service")
    nodes = hit.get("_snapshot_nodes") or []
    swarm = hit.get("_swarm_current") or {}
    tasks = evidence.get("tasks", swarm.get("tasks")) or []
    containers = evidence.get("containers") or []
    docker_collection = kind == "docker_service" and service == "@docker"
    if docker_collection:
        containers = []
    elif kind == "docker_service" and not evidence and not containers and (hit.get("rule") or {}).get("snapshot_docker") is not False:
        for node in nodes:
            if not isinstance(node, dict):
                continue
            for container in node.get("containers") or []:
                if isinstance(container, dict) and container_matches_service(container, service):
                    containers.append(dict(container, node=node.get("node") or node.get("role")))
    diagnostics = (hit.get("_docker_diagnostics") or hit.get("_swarm_diagnostics") or [])
    if not diagnostics:
        for node in nodes:
            if isinstance(node, dict) and node.get("diagnostics"):
                diagnostics.append(dict(node["diagnostics"], node=node.get("node") or node.get("role")))
        snapshot = hit.get("_snapshot") or {}
        if isinstance(snapshot, dict):
            diagnostics.extend((snapshot.get("swarm") or {}).get("diagnostics") or [])
    if docker_collection:
        diagnostics = []
    if not (service or containers or tasks or diagnostics):
        return ""
    recovered = hit.get("recovery") is True or hit.get("status") == "recovered"
    color, border, background = ("#17684e", "#a7d7c6", "#f0faf5") if recovered else ("#9a3412", "#e9b5a8", "#fff8f4")
    title = "恢复对象与排查信息" if recovered else "故障对象与排查信息"
    out = [
        f'<div class="cd-service-incident" style="margin:20px 0;padding:14px;border:1px solid {border};'
        f'border-radius:8px;background:{background}">'
        f'<h2 style="margin:0 0 8px;font-size:18px;color:{color}">{title}</h2>'
    ]
    out.append(_fields_html([
        ("采集项" if docker_collection else "服务", "Docker 容器状态采集" if docker_collection else service),
        ("告警值", hit.get("value", evidence.get("value"))),
        ("阈值", hit.get("threshold", evidence.get("threshold"))),
        ("副本", evidence.get("replicas_text") or swarm.get("replicas_text")) if not docker_collection else ("", None),
    ]))
    image = evidence.get("image") or swarm.get("image")
    if image:
        out.append(_fields_html([("服务镜像", image)]))
    if evidence.get("update_state"):
        out.append(_fields_html([("更新状态", evidence["update_state"])]))
    if docker_collection:
        for node in (evidence.get("nodes") or nodes)[:12]:
            if isinstance(node, dict):
                out.append(_fields_html([
                    ("区域", node.get("region_label") or node.get("region")),
                    ("节点", node.get("node") or node.get("role")),
                    ("采集说明", _diagnostic_text(node.get("collection_error"))),
                ]))
    elif kind == "docker_service":
        for c in containers[:12]:
            if not isinstance(c, dict):
                continue
            out.append(_fields_html([
                ("容器", c.get("name") or c.get("Names") or c.get("Name")),
                ("节点", c.get("node")), ("状态", c.get("state") or c.get("State") or c.get("status") or c.get("Status")),
                ("重启次数", c.get("restarts")), ("错误", _diagnostic_text(c.get("error"))),
            ]))
            out.append(_fields_html([
                ("镜像", c.get("image") or c.get("Image")),
                ("CPU", c.get("cpu")), ("内存", c.get("mem")),
                ("启动时间", c.get("started_at")),
            ]))
    else:
        def task_rank(task):
            if not isinstance(task, dict):
                return 2
            current = str(task.get("current") or task.get("CurrentState") or "").lower()
            desired = str(task.get("desired") or task.get("DesiredState") or "").lower()
            if task.get("error") or task.get("Error"):
                return 0
            if desired == "running" and not current.startswith("running"):
                return 0
            if current.startswith(("failed", "rejected", "orphaned")):
                return 1
            return 2
        for task in sorted(tasks, key=task_rank)[:12]:
            if not isinstance(task, dict):
                continue
            out.append(_fields_html([
                ("任务", task.get("name") or task.get("Name")),
                ("节点", task.get("node") or task.get("Node")),
                ("当前状态", task.get("current") or task.get("CurrentState")),
                ("期望状态", task.get("desired") or task.get("DesiredState")),
                ("错误", _diagnostic_text(task.get("error") or task.get("Error"))),
            ]))
    for diagnostic in diagnostics[:3]:
        if not isinstance(diagnostic, dict):
            continue
        out.append(_fields_html([
            ("诊断节点", diagnostic.get("node") or diagnostic.get("role")),
            ("任务", diagnostic.get("task_id")), ("状态", diagnostic.get("state")),
            ("错误", _diagnostic_text(diagnostic.get("error"))),
            ("说明", _diagnostic_text(diagnostic.get("message"))),
        ]))
        lines = diagnostic.get("lines") or []
        if lines:
            selected = lines[:1] + lines[1:][-5:]
            if len(lines) > len(selected):
                out.append('<p style="font-size:12px;color:#64748b">仅展示首行与最近 5 行，更多日志见告警详情。</p>')
            out.append('<pre style="white-space:pre-wrap;word-break:break-word;background:#f3f4f6;'
                       'color:#374151;padding:10px;font-size:12px;line-height:1.5">'
                       + "\n".join(text(_diagnostic_text(line)) for line in selected) + '</pre>')
    out.append("</div>")
    return "".join(out)


def table(title, headers, rows, *, resource=False, sortable=False):
    if not rows:
        return ""
    cells = "padding:10px 9px;line-height:1.45;text-align:left;vertical-align:middle;overflow-wrap:anywhere;word-break:break-word;border-bottom:1px solid #e5e7eb"
    result = [
        f'<h3 style="margin:22px 0 10px;'
        f'color:#111827;font-size:18px;font-weight:700;line-height:1.25">{title}</h3>',
        f'<table class="{"cd-res" if resource else "cd-lines"}" width="100%" style="border-collapse:collapse;'
        'font-size:13px;font-variant-numeric:tabular-nums;table-layout:fixed;color:#374151"><thead><tr>',
    ]
    for label, width in headers:
        heading = label
        if sortable and label in ('CPU', '系统占比'):
            marker = 'cpu' if label == 'CPU' else 'share'
            heading = f'<!--cdp-sort-{marker}-->{label}<!--/cdp-sort-->'
        result.append(
            f'<th width="{width}%" style="{cells};background:#f8f9fb;font-size:13px;font-weight:600;color:#374151">{heading}</th>'
        )
    result.append("</tr></thead><tbody>")
    for row in rows:
        result.append("<tr>")
        for (label, _), value in zip(headers, row):
            hint = f'<small style="display:none;color:#64748b">{label}</small>'
            result.append(f'<td style="{cells}">{hint}{value}</td>')
        result.append("</tr>")
    return "".join(result) + "</tbody></table>"


def swarm_table(scheduler, node):
    services = node.get("swarm_services")
    if not isinstance(services, list):
        return '<p style="color:#945208">Swarm 服务 · 暂无有效的集群快照</p>'
    if not services:
        return "<p>Swarm 服务 · 本次采样未发现服务</p>"
    rows = []
    for service in services:
        if not isinstance(service, dict):
            continue
        name = service.get("name") or service.get("Name")
        replicas = str(service.get("replicas") or service.get("Replicas") or "")
        match = re.match(r"\s*(\d+)\s*/\s*(\d+)", replicas)
        state = service.get("update_state")
        if state in ("paused", "rollback_paused"):
            rank, label = 0, "更新暂停" if state == "paused" else "回滚暂停"
        elif state in ("updating", "rollback_started"):
            rank, label = 1, "更新中" if state == "updating" else "回滚中"
        elif not match:
            rank, label = 2, "未知"
        else:
            actual, desired = map(int, match.groups())
            if actual != desired:
                rank, label = 0, "副本不足" if actual < desired else "副本超出"
            else:
                rank, label = 3, "正常" if desired else "已缩容至 0"
        image = str(service.get("image") or service.get("Image") or "").split("@sha256:")[0]
        color = ("#ba253b", "#945208", "#64748b", "#17684e")[rank]
        rows.append((rank, [text(name), text(replicas), f'<b style="color:{color}">{label}</b>',
                            text(service.get("mode") or service.get("Mode")), text(image)]))
    rows.sort(key=lambda item: item[0])
    stamp = scheduler._node_snapshot_time(node.get("swarm_at"))
    title = f"🌐 Swarm 服务 · {len(rows)} 项" + ("（前 20 项）" if len(rows) > 20 else "")
    if stamp:
        title += f' <span style="font-weight:400;font-size:12px;color:#64748b">{text(stamp)}</span>'
    return table(title, [("服务", 25), ("运行 / 期望", 15), ("状态", 15), ("模式", 15), ("镜像", 30)],
                 [row for _, row in rows[:20]])


def network_rows(scheduler, stats):
    """Use each NIC's own link speed. A missing link speed is not zero usage."""
    nics = [nic for nic in stats.get("interfaces") or [] if isinstance(nic, dict)][:8]
    def number(value):
        try:
            n = float(value)
            return n if math.isfinite(n) and n >= 0 else None
        except (TypeError, ValueError, OverflowError):
            return None

    for nic in nics or [{}]:
        speed = number(nic.get("speed_mbps"))
        rates, shares = [], []
        for key, label in (("tx", "↑"), ("rx", "↓")):
            rate = number(nic.get(key + "_rate"))
            if rate is None and len(nics) <= 1:
                rate = number(stats.get("net_" + key + "_rate"))
            mbps = rate * 8 / 1_000_000 if rate is not None else None
            rate_text = text(scheduler._node_snapshot_rate(rate))
            bandwidth = f"（{mbps:.2f} Mbps）" if mbps is not None else ""
            rates.append(f'<span style="white-space:nowrap">{label} {rate_text}{bandwidth}</span>')
            if speed:
                share = f"{mbps / speed:.2%}" if mbps is not None else "—"
                if mbps and mbps / speed < 0.0001:
                    share = "&lt;0.01%"
                shares.append(f"{label} {share}")
        name = "网络" + (" · " + text(nic.get("name")) if len(nics) > 1 else "")
        yield [name, "<br>".join(shares) or "—", f"{speed:g} Mbps" if speed else "—", "<br>".join(rates)]


def trends(scheduler, hit):
    """Read bounded archive windows and render only after returning the DB connection."""
    from backend.http_api import ResourceAPI, MACHINE_HISTORY_WINDOWS
    from backend.resource_image import IMAGE_WINDOWS, render_machine_resource_image

    window = (hit.get("rule") or {}).get("email_trend_window") or "1h"
    if window not in IMAGE_WINDOWS:
        window = "1h"
    store = getattr(scheduler.api, "_queue_store", None)
    images, blocks = [], []
    nodes = (hit.get("_snapshot_nodes") or [])[:30]
    for index, node in enumerate(nodes):
        region, role = node.get("region"), node.get("role")
        who = text(" · ".join(str(x) for x in (region, role) if x))
        if index >= 4:
            if index == 4:
                blocks.append('<p>邮件最多附 4 台趋势图，其余节点请查看历史数据。</p>')
            break
        try:
            if not store or not region or not role or not node.get("sampled_at"):
                blocks.append(f'<small>{who} 暂无历史趋势</small>')
                continue
            end = datetime.fromtimestamp(float(node["sampled_at"]), timezone.utc)
            start = end - timedelta(seconds=MACHINE_HISTORY_WINDOWS[window][0])
            with store._repository(index=False) as (repo, _):
                repo.cursor.execute(
                    "SELECT m.id FROM MACHINE m JOIN REGION r ON r.id=m.region_id "
                    "WHERE m.del_flag=0 AND r.del_flag=0 AND r.region_code=%s AND m.machine_role=%s "
                    "ORDER BY m.ordinal,m.id LIMIT 1", (region, role))
                machine = repo.cursor.fetchone()
                series = ResourceAPI.machine_series(repo.cursor, machine["id"], "custom",
                    start=start.isoformat(), end=end.isoformat()) if machine else {}
            if len(series.get("items") or []) < 2:
                blocks.append(f'<small>{who} 历史采样不足，暂无法绘制趋势</small>')
                continue
            template = {"history_window": window, "layout": "custom",
                        "elements": ["chart_cpu", "chart_memory", "chart_disk", "chart_load"]}
            png = render_machine_resource_image(node, series, template, {
                "kind": hit.get("kind"), "metric": hit.get("metric"),
                "phase": "告警恢复" if hit.get("recovery") else "告警触发"})
            if not png.startswith(b"\x89PNG\r\n\x1a\n") or len(png) > 1536 * 1024:
                raise ValueError("invalid trend PNG")
            slug = re.sub(r"[^a-zA-Z0-9_-]", "_", f"{region}-{role}")[:64]
            filename = f"trend-{index+1}-{slug}-{window}.png"
            cid = f"trend-{uuid.uuid4().hex}@clouddeploy.local"
            images.append({"filename": filename, "cid": cid, "data": base64.b64encode(png).decode("ascii")})
            blocks.append(
                '<div style="margin:14px 0 6px">'
                '<div style="padding:10px 14px;background:#edf5ff;color:#195eab;'
                'border-radius:7px;font-size:14px;font-weight:600">'
                f'📉 资源趋势 · {IMAGE_WINDOWS[window]} · {who}</div>'
                f'<img src="cid:{cid}" alt="{who} 资源趋势" width="840" '
                'style="display:block;width:100%;max-width:840px;height:auto;margin:10px auto 0"></div>')
        except Exception:
            logging.getLogger(__name__).exception("Cannot render mail trend for %s/%s", region, role)
            blocks.append(f'<small>{who} 暂时无法生成趋势图</small>')
    return blocks, images


def render(scheduler, hit, detailed=True, trend_blocks=()):
    size, pct = scheduler._node_snapshot_size_kb, scheduler._node_snapshot_percent_text
    rule = hit.get("rule") or {}
    result = [incident_html(scheduler, hit)] if detailed else []
    for index, node in enumerate((hit.get("_snapshot_nodes") or [])[:30]):
        stats = node.get("stats") or {}
        data = scheduler._node_v8_metrics(node)
        stamp = (
            scheduler._node_snapshot_time(node.get("sampled_at"))
            if node.get("sampled_at")
            else "时间未知"
        )
        name = " · ".join(
            text(x)
            for x in (
                node.get("region_label") or node.get("region"),
                node.get("node") or node.get("role"),
                node.get("ip"),
            )
            if x
        )
        result.append(
            '<div style="margin-top:22px;overflow-wrap:anywhere">'
            '<h2 style="margin:0 0 8px;color:#111827;font-size:18px;font-weight:700;line-height:1.45">📊 系统概览</h2>'
        )
        if len(hit.get("_snapshot_nodes") or []) > 1:
            result.append(f'<div style="color:#374151;font-size:14px"><b>主机：</b>{name}</div>')
        elif node.get("ip"):
            result.append(f'<div style="color:#374151;font-size:14px"><b>IP：</b>{text(node["ip"])}</div>')
        if node.get("last_known"):
            result.append(
                f'<p style="color:#ac4b07">最后有效采样 {text(stamp)} · 当前状态未知</p>'
            )
        else:
            result.append(
                f'<div style="color:#5c7089;font-size:13px;margin-top:3px">采样 {text(stamp)}</div>'
            )
        extra = [
            ("系统", data["os"]),
            ("运行时间", data["uptime"]),
            ("CPU", stats.get("cpu_model")),
            ("负载", data["load"] or stats.get("load1")),
            ("进程数", stats.get("processes")),
            ("登录用户", stats.get("logged_users")),
            ("TCP 连接", stats.get("tcp_connections")),
        ]
        facts = [(k, v) for k, v in extra if v not in ("", None)]
        result.extend(_fields_html(facts[i:i + 3]) for i in range(0, len(facts), 3))
        if not stats:
            result.append("<p>没有可用的主机采样，以下仅展示已归档的明细。</p>")
        cpu = " · ".join(
            label + " " + text(pct(stats[key]))
            for key, label in [
                ("cpu_user", "用户"),
                ("cpu_sys", "系统"),
                ("cpu_iowait", "I/O 等待"),
                ("cpu_steal", "Steal"),
            ]
            if stats.get(key) is not None
        )
        rows = [
            [
                "CPU",
                usage(data["cpu"]["pct"], True),
                text(data["cpu"]["sub"]),
                cpu or "—",
            ]
        ]
        for key, title in [("mem", "内存"), ("swap", "Swap"), ("disk", "磁盘 /")]:
            item = data[key]
            value = item["pct"]
            if key == "swap" and value == "—" and stats.get("swap_used") is not None:
                try:
                    value = pct(
                        100 * float(stats["swap_used"]) / float(stats["swap_total"])
                    )
                except (TypeError, KeyError, ValueError, ZeroDivisionError):
                    pass
            rows.append(
                [
                    title,
                    usage(value, True),
                    text(item["total"]),
                    "已用 " + text(item["used"])
                    if key == "swap"
                    else "可用 " + text(item["avail"]),
                ]
            )
        root = scheduler._node_root_mount(node)
        total, used = root.get("inode_total"), root.get("inode_used")
        if root.get("inode_pct") is not None or total is not None:
            inode_pct = data["inode"]["pct"]
            detail = "已用 " + text(used)
            if str(total).isdigit() and str(used).isdigit() and 0 <= int(used) <= int(total):
                total, used = int(total), int(used)
                if total and root.get("inode_pct") is None:
                    inode_pct = f"{used / total:.1%}"
                detail = f"已用 {used:,}<br>可用 {total - used:,}"
                total = f"{total:,}"
            rows.append(["根分区 inode", usage(inode_pct, True), text(total), detail])
        rows.extend(network_rows(scheduler, stats))
        result.append(
            table(
                "📈 资源使用情况",
                [
                    ("资源", 19),
                    ("使用率", 24),
                    ("总计", 19),
                    ("可用 / 速率 / 明细", 38),
                ],
                rows,
                resource=True,
            )
        )
        disk_top = (
            node.get("disk_top") if isinstance(node.get("disk_top"), dict) else {}
        )
        deleted = disk_top.get("deleted_open") or node.get("deleted_open") or {}
        if deleted.get("file_count"):
            prefix = "至少 " if deleted.get("partial") else ""
            result.append(
                '<p style="padding:10px 12px;background:#fff6e7;color:#92400e;font-size:13px">'
                f'<b>已删除仍被占用 · {prefix}{text(size(deleted.get("allocated_kb")))}'
                f' · {text(deleted["file_count"])} 个文件</b><br>'
                '进程仍持有已删除文件，可用 lsof +L1 定位。</p>'
            )
        sources = [
            text(nic.get("name")) + " · " + text(nic.get("speed_mbps")) + " Mbps（"
            + text("云元数据" if nic.get("speed_source") == "cloud-meta" else nic.get("speed_source") or "来源未知") + "）"
            for nic in (stats.get("interfaces") or [])[:8]
            if isinstance(nic, dict) and nic.get("speed_mbps")
        ]
        source = "、".join(sources) if sources else "未采集到链路速率，无法计算占比"
        interval = "采样间隔 " + text(stats["sample_seconds"]) + " 秒 · " if stats.get("sample_seconds") else ""
        result.append('<small style="color:#64748b">' + interval + source +
                      ' · 网络使用率按各网卡的上下行速率分别计算</small>')
        if index < len(trend_blocks):
            result.append(trend_blocks[index])
        if detailed and hit.get("metric") == "disk":
            result.append(
                table(
                    "📁 目录占用排行",
                    [("目录", 70), ("占用", 30)],
                    [
                        [
                            text(row.get("path") or row.get("name")),
                            text(size(row.get("used_kb"))),
                        ]
                        for row in (disk_top.get("items") or [])[:5]
                        if isinstance(row, dict)
                    ],
                )
            )
        containers = (
            node.get("containers") or []
            if rule.get("snapshot_docker") is not False and not (
                hit.get("kind") == "docker_service" and hit.get("service") == "@docker"
            )
            else []
        )
        if (
            detailed
            and rule.get("snapshot_top") is not False
            and hit.get("metric") != "disk"
        ):
            for key, label in [("cpu_top", "CPU"), ("procs", "内存")]:
                if (
                    key == "procs"
                    and hit.get("metric") not in ("mem", "swap")
                    and (node.get("cpu_top") or node.get("cpu_sample"))
                ):
                    continue
                if (
                    key == "cpu_top"
                    and hit.get("metric") in ("mem", "swap")
                    and node.get("procs")
                ):
                    continue
                raw = node.get(key) or []
                if isinstance(raw, dict):
                    raw = raw.get("top") or raw.get("rows") or raw.get("items") or []
                rows = []
                for proc in process_rows(raw, containers, 5):
                    assoc = proc.get("container_name") or "-"
                    rows.append(
                        [
                            text(proc.get("name")) + "<br>" + text(proc.get("pid")),
                            text(proc.get("user")),
                            usage(pct(proc.get("cpu")))
                            + ("<br>整机 " + text(pct(proc["host_cpu"])) if "host_cpu" in proc else ""),
                            usage(pct(proc.get("mem")))
                            + "<br>"
                            + text(size(proc.get("rss_kb"))),
                            text(assoc),
                            text(proc.get("workload")),
                        ]
                    )
                if key == "cpu_top":
                    result.append(
                        '<p style="font-size:12px;color:#64748b;line-height:1.5">'
                        + text(cpu_sample_note(node, scheduler._node_snapshot_time)) + '</p>'
                    )
                result.append(
                    table(
                        "🔥 " + label + " 占用 Top 5",
                        [
                            ("进程 / PID", 16),
                            ("用户", 10),
                            ("CPU", 11),
                            ("内存 / RSS", 15),
                            ("关联容器", 22),
                            ("命令摘要", 26),
                        ],
                        rows,
                    )
                )
        if detailed and node.get("swarm_manager"):
            result.append(swarm_table(scheduler, node))
        running = [c for c in containers if container_running(c)]
        if detailed and running:
            by_name = {
                str(s.get("Name") or s.get("Container") or "").lstrip("/").lower(): s
                for s in node.get("container_stats") or []
                if isinstance(s, dict)
            }
            by_id = {
                str(s.get("ID") or "").lower(): s
                for s in node.get("container_stats") or []
                if isinstance(s, dict) and s.get("ID")
            }
            entries = []
            for c in running:
                name = str(c.get("Names") or c.get("Name") or "").lstrip("/")
                m = by_name.get(name.lower()) or by_id.get(str(c.get("ID") or "").lower()) or {}
                memory = m.get("MemUsage")
                share = "—"
                match = re.match(r"^([\d.]+)\s*([KMGT]?)i?B", str(memory), re.I)
                if match and stats.get("mem_total"):
                    try:
                        share = pct(
                            float(match[1])
                            * 1024 ** (" KMGT".index(match[2].upper() or " ") - 1)
                            * 100
                            / float(stats["mem_total"])
                        )
                    except (ValueError, TypeError, ZeroDivisionError):
                        pass
                entries.append((
                    _percent_number(m.get("CPUPerc")), name,
                    [
                        text(name),
                        text(c.get("Image")),
                        text(c.get("Status") or c.get("State")),
                        usage(m.get("CPUPerc")),
                        text(memory),
                        usage(m.get("MemPerc")),
                        usage(share),
                    ],
                ))
            entries.sort(key=lambda entry: (-entry[0], entry[1].casefold()))
            rows = [entry[2] for entry in entries[:20]]
            result.append('<p style="font-size:12px;color:#64748b">仅显示运行中容器，默认按 CPU 降序。'
                          '可在告警详情按 CPU 或系统占比排序。</p>')
            result.append(
                table(
                    "🐳 Docker 容器" + (" · 前 20 项" if len(running) > 20 else "")
                    + (" · 独立采样 " + text(scheduler._node_snapshot_time(node["containers_at"]))
                       if node.get("containers_at") else " · 采样时间未知"),
                    [
                        ("名称", 19),
                        ("镜像", 18),
                        ("状态 / 时长", 15),
                        ("CPU", 10),
                        ("内存 / 限额", 16),
                        ("容器内存", 11),
                        ("系统占比", 11),
                    ],
                    rows,
                    sortable=True,
                )
            )
        result.append("</div>")
        if sum(map(len, result)) > 74000 and len(hit.get("_snapshot_nodes") or []) > 1:
            result.append("<p>更多节点请打开告警详情查看。</p>")
            break
    return "".join(result)
