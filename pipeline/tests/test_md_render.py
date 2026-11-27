# -*- coding: utf-8 -*-
"""18:09 两处修复回归：①待阅产出 .md 渲染（表格/标题/加粗）②批阅/重做弹窗不再泄漏空的处理类型下拉"""
import os, re, subprocess, sys, tempfile

BASE = os.path.dirname(os.path.abspath(__file__))
DASH = os.path.join(BASE, r"..\..\个人工作台\workbench\dashboard.html")
DASH = os.path.normpath(DASH)
REVIEW = os.path.join(os.path.dirname(DASH), "review.html")

PASS = [0]
def ok(cond, msg):
    if cond:
        PASS[0] += 1
        print("  ok  " + msg)
    else:
        print("  FAIL " + msg)
        sys.exit(1)

dash = open(DASH, encoding="utf-8").read()
rev = open(REVIEW, encoding="utf-8").read()

print("=== 1. 批阅/重做弹窗：处理类型下拉不再泄漏 ===")
ok(".note-route.hide," in dash or ".note-route.hide{" in dash,
   "CSS 补上 .note-route.hide（之前漏了，hide 类无效导致空下拉出现在所有弹窗）")
m = re.search(r"\.note-route\.hide[^{]*\{[^}]*display:none", dash)
ok(m is not None, ".note-route.hide 规则带 display:none")
m = re.search(r"\.note-answer-t\.hide[^{]*\{[^}]*display:none", dash)
ok(m is not None, ".note-answer-t.hide 规则带 display:none（你的回答* 星标同样只在追问弹窗出现）")
ok('ASK_ROUTES' not in dash, "ASK_ROUTES 处理类型下拉整体删除（铁律：追问只收答案）")
i_open = dash.find("function openNote")
i_close = dash.find("function closeNote")
block = dash[i_open:i_close]
ok('sel.innerHTML=""' in block, "openNote 不带 routes 时清空下拉，不留脏选项")

print("=== 2. 产出 .md 渲染：函数与样式 ===")
ok("function mdRender" in dash and "function mdInline" in dash, "dashboard 有 mdRender/mdInline")
ok("function mdRender" in rev, "review.html 同款渲染器")
ok(".md-body table{" in dash and "table-layout:fixed" in dash, "md 表格样式 table-layout:fixed（不横向溢出）")
ok("word-break:break-word" in dash.split(".md-body table{")[1][:200], "md 表格强制换行")
# 21:58 需求方：文档交付物审阅版统一 HTML（preview.html 整页）+ 超链接，卡片不再平铺长文
ok("preview.html?id=" in dash and "out-prev" in dash and "打开 HTML 审阅版" in dash,
   "dashboard 文档产出给 HTML 审阅版超链接")
ok("preview.html?id=" in rev and "打开 HTML 审阅版" in rev,
   "review.html 同款审阅版链接")
prev = open(os.path.join(os.path.dirname(DASH), "preview.html"), encoding="utf-8").read()
ok("function mdRender" in prev and "mdRender(j.content)" in prev, "preview.html 整页走 mdRender")
ok(r"/\.(md|markdown)$/i.test" in prev, "preview.html 只对 .md 走渲染，txt 等走原文")
ok("window.print()" in prev, "审阅版可打印 / 存 PDF")
SERVE = os.path.join(os.path.dirname(DASH), "serve.py")
sv = open(SERVE, encoding="utf-8").read()
ok("def read_req_file" in sv and '"/api/req_file"' in sv, "serve 有单文件全文接口（预览用，不截断）")
ok("os.walk" in sv and '"preview"' in sv, "产出清单递归子目录，文档带 preview 标记")

print("=== 3. node 实测 mdRender 渲染结果 ===")
js = "\n".join(re.findall(r"<script[^>]*>(.*?)</script>", dash, re.S))
stub = r"""
const __els = new Map();
function __el(id){
  if(!__els.has(id)) __els.set(id, {
    id, innerHTML:"", textContent:"", value:"", style:{}, dataset:{},
    classList:{add(){},remove(){},toggle(){},contains(){return false;}},
    querySelector(){return null;}, querySelectorAll(){return [];},
    closest(){return null;}, appendChild(){}, addEventListener(){}, focus(){},
    scrollIntoView(){}, click(){}
  });
  return __els.get(id);
}
global.document = {
  getElementById:__el, querySelectorAll:()=>[], querySelector:()=>null,
  addEventListener:()=>{}, activeElement:null, body:__el("body")
};
global.location={protocol:"http:",href:"http://127.0.0.1:8765/",reload(){}};
const __store = new Map();
global.localStorage = {getItem:k=>__store.has(k)?__store.get(k):null,
                       setItem:(k,v)=>__store.set(k,String(v)), removeItem:k=>__store.delete(k)};
global.fetch = () => new Promise(()=>{});
global.setInterval = () => 0;
global.setTimeout = () => 0;
global.clearTimeout = () => {};
global.MutationObserver = class { observe(){} };
global.window = {addEventListener:()=>{}, scrollTo:()=>{}};
global.alert = () => {};
global.FileReader = class { readAsDataURL(){} };
"""
probe = r"""
let bad = [];
const sample = [
  "# 标题一",
  "## 二、主要讲了什么",
  "开头 **加粗** 和 `行内代码` 以及 *斜体*。",
  "| 要点 | 按原文整理的内容 | 原文位置 |",
  "|---|---|---|",
  "| 文件主体 | 基金会名称为「某某基金会」 | 第7-8行 |",
  "| 核心结论 | **原则同意**作为发起单位 | 第22行 |",
  "- 列表项甲",
  "- 列表项乙",
  "1. 有序一",
  "2. 有序二",
  "> 引用一句",
  "```",
  "<script>alert(1)</script>",
  "```",
  "<img src=x onerror=alert(1)> 直接的尖括号"
].join("\n");
const html = mdRender(sample);
console.log("  mdRender 输出 " + html.length + " 字符");
if(html.indexOf("<table>")<0) bad.push("表格没渲染成 <table>");
if(html.indexOf("<th>要点</th>")<0) bad.push("表头没渲染成 <th>");
if(html.indexOf("<td>文件主体</td>")<0) bad.push("表格单元格没渲染成 <td>");
if(html.indexOf("<strong>原则同意</strong>")<0) bad.push("表格内加粗没渲染");
if(html.indexOf("<h1>标题一</h1>")<0) bad.push("h1 没渲染");
if(html.indexOf("<h2>二、主要讲了什么</h2>")<0) bad.push("h2 没渲染");
if(html.indexOf("<strong>加粗</strong>")<0) bad.push("加粗没渲染");
if(html.indexOf("<code>行内代码</code>")<0) bad.push("行内代码没渲染");
if(html.indexOf("<em>斜体</em>")<0) bad.push("斜体没渲染");
if(html.indexOf("<li>列表项甲</li>")<0) bad.push("无序列表没渲染");
if(html.indexOf("<ol>")<0) bad.push("有序列表没渲染");
if(html.indexOf("<blockquote>")<0) bad.push("引用没渲染");
if(html.indexOf("<pre><code>")<0) bad.push("代码块没渲染");
if(html.indexOf("<script>")>=0 || html.indexOf("<img")>=0) bad.push("尖括号没转义（XSS）");
if(html.indexOf("&lt;script&gt;")<0) bad.push("代码块内容应被转义");
/* openNote：不带 routes 时下拉必须清空 */
openNote({title:"批阅通过，归档（可补充备注）",hint:"没有补充直接点确认即可。",okText:"确认归档"},()=>{});
const sel = __el("noteRoute");
if(sel.innerHTML!=="") bad.push("批阅弹窗没清空处理类型下拉");
if(sel.innerHTML.indexOf("option")>=0) bad.push("批阅弹窗下拉里仍有 option");
if(__el("noteAnswerTitle").innerHTML!=="" ) {} // 无害
openNote({title:"回答追问",hint:"",requireAnswer:true},()=>{});
if(typeof ASK_ROUTES!=="undefined") bad.push("ASK_ROUTES 仍在（追问下拉没删干净）");
if(sel.innerHTML!=="") bad.push("回答弹窗也不该再出处理类型下拉");
if(bad.length){ console.error("SMOKE_FAIL\n - "+bad.join("\n - ")); process.exit(1); }
console.log("SMOKE_OK");
"""
tmp = tempfile.mkdtemp(prefix="wb_md_")
p = os.path.join(tmp, "t.js")
open(p, "w", encoding="utf-8").write(stub + js + probe)
r = subprocess.run(["node", p], capture_output=True, text=True, encoding="utf-8", timeout=60)
print(r.stdout.strip())
if r.returncode != 0:
    print("STDERR:", r.stderr.strip()[:600])
ok(r.returncode == 0, "node 冒烟：md 渲染 + 弹窗下拉行为")

print("\n全部通过：%d 项" % PASS[0])
