/**
 * 用 Chrome DevTools 协议实测页面布局。
 *
 * 检查项：
 *  1. 横向溢出（document.scrollWidth > innerWidth）——197 张表格在窄屏的主要风险
 *  2. 侧边栏 .book-summary 在桌面可见、在手机隐藏（由主题的 media query 控制）
 *  3. 汉堡按钮在手机端存在
 *  4. 表格确实可横向滚动（scrollWidth > clientWidth）
 *  5. 搜索索引能否加载
 *
 * 用法：node verify-layout.mjs <base-url>
 */
import http from 'node:http'

const BASE = process.argv[2] ?? 'http://127.0.0.1:8199'
const PORT = 9222

const get = (path) =>
  new Promise((resolve, reject) => {
    http
      .get({ host: '127.0.0.1', port: PORT, path }, (res) => {
        let d = ''
        res.on('data', (c) => (d += c))
        res.on('end', () => resolve(JSON.parse(d)))
      })
      .on('error', reject)
  })

const send = (ws, id, method, params = {}) =>
  new Promise((resolve) => {
    const onMsg = (raw) => {
      const m = JSON.parse(raw.toString())
      if (m.id === id) {
        ws.off('message', onMsg)
        resolve(m.result)
      }
    }
    ws.on('message', onMsg)
    ws.send(JSON.stringify({ id, method, params }))
  })

const sleep = (ms) => new Promise((r) => setTimeout(r, ms))

const VIEWPORTS = [
  { name: '手机 390×844 (iPhone)', width: 390, height: 844, mobile: true },
  { name: '手机 360×780 (安卓)', width: 360, height: 780, mobile: true },
  { name: '平板 820×1180 (iPad)', width: 820, height: 1180, mobile: true },
  { name: '桌面 1400×900', width: 1400, height: 900, mobile: false },
]

const PAGES = ['06-agent-loop.html', '01-repo-map.html', '19-customize-2.html', 'index.html']

const PROBE = `(() => {
  const de = document.documentElement;
  const summary = document.querySelector('.book-summary');
  const toggle = document.querySelector('.book-header .btn.js-toolbar-action, .book-header .btn, .book-header [class*=toggle]');
  const tables = [...document.querySelectorAll('.page-inner table')];
  const scrollableTables = tables.filter(t => t.scrollWidth > t.clientWidth + 1).length;
  const pre = [...document.querySelectorAll('.page-inner pre')];
  return {
    innerWidth: window.innerWidth,
    docScrollWidth: de.scrollWidth,
    bodyScrollWidth: document.body.scrollWidth,
    overflow: Math.max(de.scrollWidth, document.body.scrollWidth) - window.innerWidth,
    summaryDisplay: summary ? getComputedStyle(summary).display : 'absent',
    summaryVisible: summary ? (() => {
      const r = summary.getBoundingClientRect();
      const cs = getComputedStyle(summary);
      // 主题在手机端用 translateX(-100%) 移出视口，而不是 display:none
      return r.width > 0 && r.right > 1 && cs.display !== 'none' && cs.visibility !== 'hidden';
    })() : false,
    summaryOffscreen: summary ? summary.getBoundingClientRect().right <= 1 : null,
    togglePresent: !!toggle,
    tableCount: tables.length,
    scrollableTables,
    preCount: pre.length,
    navLinks: document.querySelectorAll('.book-summary .summary a[href$=".html"], .book-summary .summary a[href="./"]').length,
    activeChapter: document.querySelector('.book-summary .summary li.active a')?.textContent?.trim() ?? null,
  };
})()`

async function main() {
  const { webSocketDebuggerUrl } = await get('/json/version')
  const { default: WebSocket } = await import('ws').catch(() => ({ default: null }))
  if (!WebSocket) {
    console.error('需要 ws 模块：npm install ws')
    process.exit(1)
  }
  const ws = new WebSocket(webSocketDebuggerUrl, { maxPayload: 64 * 1024 * 1024 })
  await new Promise((r) => ws.on('open', r))

  let id = 0
  // 直接新建一个标签页并用它返回的 targetId，避免依赖 /json/list 的时序
  const created = await send(ws, ++id, 'Target.createTarget', { url: 'about:blank' })
  const targetId = created?.targetId
  if (!targetId) throw new Error('Target.createTarget 未返回 targetId: ' + JSON.stringify(created))
  const { sessionId } = await send(ws, ++id, 'Target.attachToTarget', { targetId, flatten: true })

  const cmd = (method, params) =>
    new Promise((resolve) => {
      const myId = ++id
      const onMsg = (raw) => {
        const m = JSON.parse(raw.toString())
        if (m.id === myId && m.sessionId === sessionId) {
          ws.off('message', onMsg)
          resolve(m.result)
        }
      }
      ws.on('message', onMsg)
      ws.send(JSON.stringify({ id: myId, sessionId, method, params }))
    })

  await cmd('Page.enable')
  const problems = []

  for (const vp of VIEWPORTS) {
    await cmd('Emulation.setDeviceMetricsOverride', {
      width: vp.width,
      height: vp.height,
      deviceScaleFactor: 2,
      mobile: vp.mobile,
    })
    console.log(`\n━━━ ${vp.name} ━━━`)
    for (const path of PAGES) {
      await cmd('Page.navigate', { url: `${BASE}/${path}` })
      await sleep(900)
      const { result } = await cmd('Runtime.evaluate', { expression: PROBE, returnByValue: true })
      const r = result.value
      const okOverflow = r.overflow <= 1
      // GitBook 主题断点是 600px：>600 侧栏并排显示（汉堡用于收起），<=600 侧栏移出视口
      const okSidebar = vp.width > 600
        ? r.summaryVisible
        : (!r.summaryVisible && r.togglePresent)
      if (!okOverflow) problems.push(`${vp.name} / ${path}: 横向溢出 ${r.overflow}px`)
      if (!okSidebar) problems.push(`${vp.name} / ${path}: 侧栏异常 (inViewport=${r.summaryVisible}, hamburger=${r.togglePresent})`)
      if (r.navLinks < 20) problems.push(`${vp.name} / ${path}: 侧边栏链接只有 ${r.navLinks} 条`)
      const mark = okOverflow && okSidebar ? '✅' : '❌'
      console.log(
        `  ${mark} ${path.padEnd(20)} 溢出 ${String(r.overflow).padStart(4)}px | ` +
          `侧栏 ${r.summaryVisible ? '显示' : '隐藏'} | 汉堡 ${r.togglePresent ? '有' : '无'} | 目录 ${r.navLinks} 条 | ` +
          `表格 ${r.tableCount}(可滚动 ${r.scrollableTables}) | 当前章 ${r.activeChapter ?? '—'}`,
      )
    }
  }

  console.log('\n━━━ 搜索索引 ━━━')
  await cmd('Page.navigate', { url: `${BASE}/search_index.json` })
  await sleep(700)
  const { result: sr } = await cmd('Runtime.evaluate', {
    expression: 'document.body.innerText.length',
    returnByValue: true,
  })
  const searchOk = (sr.value ?? 0) > 100000
  console.log(`  ${searchOk ? '✅' : '❌'} search_index.json 可加载（${sr.value} 字符）`)
  if (!searchOk) problems.push('搜索索引不可用')

  ws.close()
  console.log('\n' + '─'.repeat(70))
  if (problems.length === 0) {
    console.log('✅ 全部通过：无横向溢出、侧边栏显隐正确、目录完整、搜索可用')
  } else {
    console.log(`❌ 发现 ${problems.length} 个问题：`)
    for (const p of problems) console.log('   ' + p)
  }
  process.exit(problems.length ? 1 : 0)
}

main().catch((e) => {
  console.error(e)
  process.exit(2)
})
