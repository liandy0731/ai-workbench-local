#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""读取 data.json，生成静态只读快照 dashboard_static.html（离线分享/备份用）。
注意：可编辑看板由 serve.py 提供（dashboard.html），本脚本只生成一份静态副本，
不会覆盖可编辑版。用法: python build_dashboard.py
"""
import json
import os

BASE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(BASE, "data.json")

IU_COLOR = {
    "重要且紧急": "#E24B4A",
    "重要不紧急": "#BA7517",
    "紧急不重要": "#185FA5",
    "不重要不紧急": "#5F5E5A",
}


def load():
    if not os.path.exists(DATA):
        return {"projects": [], "tasks": []}
    with open(DATA, encoding="utf-8") as f:
        return json.load(f)


TEMPLATE = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>智能工作台 · 快照</title>
<style>
:root{--primary:#6366F1;--bg:#f5f6fa;--card:#fff;--text:#1f2330;--muted:#6b7280;--border:#e6e8ef;}
*{box-sizing:border-box;margin:0;padding:0}
body{font-family:-apple-system,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif;background:var(--bg);color:var(--text);padding:24px;}
h1{font-size:22px;color:var(--primary);}
.date{color:var(--muted);font-size:13px;margin-bottom:20px;}
.section-title{font-size:17px;margin:18px 0 12px;}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(280px,1fr));gap:16px;}
.card{background:var(--card);border-radius:12px;padding:16px;border-left:4px solid var(--primary);box-shadow:0 1px 3px rgba(0,0,0,.06);}
.card h3{font-size:15px;margin-bottom:8px;}
.pill{display:inline-block;font-size:12px;padding:2px 8px;border-radius:10px;background:#eef0f4;color:var(--muted);margin-right:6px;}
.card p{font-size:13px;color:var(--muted);line-height:1.6;margin-top:6px;}
.card .meta{font-size:12px;color:var(--text);margin-top:8px;}
table{width:100%;border-collapse:collapse;background:var(--card);border-radius:12px;overflow:hidden;box-shadow:0 1px 3px rgba(0,0,0,.06);}
th,td{padding:10px 12px;text-align:left;font-size:13px;border-bottom:1px solid var(--border);vertical-align:top;}
th{background:#fafbff;color:var(--muted);font-weight:600;}
tr:last-child td{border-bottom:none;}
.iu{display:inline-block;padding:2px 8px;border-radius:10px;font-size:12px;color:#fff;}
.empty{color:var(--muted);font-size:13px;padding:24px;text-align:center;background:#fff;border-radius:12px;border:1px dashed var(--border);}
</style>
</head>
<body>
<h1>🧰 智能工作台（静态快照）</h1>
<div class="date" id="date"></div>
<h2 class="section-title">📂 项目</h2>
<div class="grid" id="projects"></div>
<h2 class="section-title">✅ 事项</h2>
<div id="tasksWrap"></div>
<script>
const data = __DATA__;
const IU_COLOR = __IU__;
document.getElementById('date').textContent = '更新于 ' + new Date().toLocaleString('zh-CN');
const projMap = {};
data.projects.forEach(function(p){ projMap[p.id] = p.name; });
const pe = document.getElementById('projects');
if(!data.projects.length){ pe.innerHTML = '<div class="empty">暂无项目</div>'; }
else pe.innerHTML = data.projects.map(function(p){
  return '<div class="card"><h3>'+p.name+'</h3>'
    + '<span class="pill">'+(p.status||'')+'</span>'
    + '<span class="iu" style="background:'+(IU_COLOR[p.importance_urgency]||'#888')+'">'+(p.importance_urgency||'未设')+'</span>'
    + (p.goal?'<p><b>目标：</b>'+p.goal+'</p>':'')
    + (p.next_step?'<p><b>下一步：</b>'+p.next_step+'</p>':'')
    + '<div class="meta">创建：'+(p.created_at||'—')+' ｜ 计划截止：'+(p.due||'—')+'</div></div>';
}).join('');
const tw = document.getElementById('tasksWrap');
if(!data.tasks.length){ tw.innerHTML = '<div class="empty">暂无事项</div>'; }
else tw.innerHTML = '<table><thead><tr><th>事项</th><th>项目</th><th>重要紧急</th><th>状态</th><th>创建</th><th>计划截止</th><th>备注</th></tr></thead><tbody>'
  + data.tasks.map(function(t){
    return '<tr><td>'+t.title+'</td><td>'+(projMap[t.project]||'—')+'</td>'
      + '<td><span class="iu" style="background:'+(IU_COLOR[t.importance_urgency]||'#888')+'">'+(t.importance_urgency||'未设')+'</span></td>'
      + '<td>'+(t.status||'')+'</td><td>'+(t.created_at||'—')+'</td><td>'+(t.due||'—')+'</td><td>'+(t.note||'')+'</td></tr>';
  }).join('') + '</tbody></table>';
</script>
</body>
</html>"""


def main():
    state = load()
    html = TEMPLATE.replace("__DATA__", json.dumps(state, ensure_ascii=False))
    html = html.replace("__IU__", json.dumps(IU_COLOR, ensure_ascii=False))
    out = os.path.join(BASE, "dashboard_static.html")
    with open(out, "w", encoding="utf-8") as f:
        f.write(html)
    print("已生成静态快照:", out)


if __name__ == "__main__":
    main()
