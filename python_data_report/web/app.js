import { palette, number, dayLabel, sparkline, volumeChart, donut } from './charts.js'

const $ = selector => document.querySelector(selector)
const page = $('#page')
const modal = $('#modal')
const picker = $('#picker')
const metrics = [
  {key:'unique', title:'Total packets', icon:'layers', color:'#3865f6'},
  {key:'live', title:'Live packets', icon:'activity', color:'#0bb18d'},
  {key:'history', title:'History packets', icon:'history', color:'#8b55ef'},
  {key:'alert', title:'Alert packets', icon:'bell', color:'#f58c22'}
]
const state = {
  library: null, report: null, trend: [], metric: metrics[0], range: 14,
  sort: null, ascending: true, page: 0, job: false, loading: false,
}
let chartObserver, toastTimer, requestId = 0
const esc = value => String(value ?? '').replace(/[&<>"']/g, char =>
  ({'&':'&amp;', '<':'&lt;', '>':'&gt;', '"':'&quot;', "'":'&#39;'})[char])
const icon = name => `<svg class="icon" aria-hidden="true"><use href="/icons.svg#${name}"/></svg>`
const pct = ratio => ratio == null ? 'N/A' : (ratio * 100).toFixed(2) + '%'
const dateText = date => date ? new Date(date.slice(0,10)+'T00:00:00').toLocaleDateString('en-US',
  {year:'numeric',month:'short',day:'numeric'}) : 'All dates'
const timestamp = iso => iso ? `${dateText(iso)} · ${iso.slice(11,19)}` : 'N/A'
const size = bytes => bytes >= 1048576 ? (bytes/1048576).toFixed(1) + ' MB' : Math.ceil(bytes/1024)+' KB'
const source = d => d.ip || d.name
const query = name => '?name=' + encodeURIComponent(name)
const download = name => `/api/download${query(name)}`
const pdfLink = report => `/api/pdf${query(report.filename)}&network=${report.network}`
const pngLink = report => `/api/png${query(report.filename)}&network=${report.network}`
const selected = value => value ? ' selected' : ''
const checked = value => value ? ' checked' : ''
const view = () => location.hash.slice(1) || 'overview'
const newButton = () => `<button class="primary" data-action="new">${icon('plus')}New report</button>`
const refreshButton = `<button data-action="refresh">${icon('refresh-cw')}Refresh</button>`
const dot = i => `<span class="dot" style="background:${palette[i % palette.length]}"></span>`

function login() {
  if (sessionStorage.getItem('packetscope-auth') === '1') {
    applyRoleVisibility()
    return true
  }
  document.body.classList.add('locked')
  document.body.insertAdjacentHTML('afterbegin', `<div class="login-screen"><form id="login-form" class="login-card">
    <img src="/kingsTrack.png" alt="APM Kingstrack India Pvt Ltd"><h1>PacketScope</h1><p>Sign in to continue</p>
    <label>Username<input name="username" autocomplete="username" required></label>
    <label>Password<input name="password" type="password" autocomplete="current-password" required></label>
    <p id="login-error" role="alert"></p><button class="primary" type="submit">Sign in</button>
  </form></div>`)
  $('#login-form').onsubmit = event => {
    event.preventDefault()
    const data = new FormData(event.target)
    const username = String(data.get('username') || '').trim().toLowerCase()
    const password = String(data.get('password') || '').trim()
    const users = JSON.parse(localStorage.getItem('packetscope-users') || '[]')
    if ((username === 'sheik' && password === '12345') || users.some(user => user.username === username && user.password === password)) {
      sessionStorage.setItem('packetscope-auth','1')
      sessionStorage.setItem('packetscope-role', username === 'sheik' ? 'admin' : 'user')
      sessionStorage.setItem('packetscope-username', username)
      $('.login-screen').remove()
      document.body.classList.remove('locked')
      applyRoleVisibility()
      render()
    } else $('#login-error').textContent = 'Invalid username or password.'
  }
  return false
}

function applyRoleVisibility() {
  const button = $('[data-action="users"]')
  if (button) button.hidden = sessionStorage.getItem('packetscope-role') !== 'admin'
  const user = $('#current-user')
  if (user) user.textContent = sessionStorage.getItem('packetscope-username') || ''
}

function users() {
  if (sessionStorage.getItem('packetscope-role') !== 'admin') return toast('Only the admin can manage users.', true)
  const list = JSON.parse(localStorage.getItem('packetscope-users') || '[]')
  openDialog('Manage users', `<form id="users-form"><div class="dialog-body">
    <p>Admin users can add multiple application users.</p>
    <div class="user-list">${list.map(user => `<div>${esc(user.username)}<button type="button" class="text-btn remove-user" data-user="${esc(user.username)}">Remove</button></div>`).join('') || '<p>No users added yet.</p>'}</div>
    <label class="field">Username<input name="username" required></label><label class="field">Password<input name="password" required></label>
    </div>${formActions('Add user')}</form>`)
  $('#users-form').onsubmit = event => {
    event.preventDefault()
    const data = new FormData(event.target), username = String(data.get('username')).trim().toLowerCase(), password = String(data.get('password')).trim()
    if (!username || !password || username === 'sheik' || list.some(user => user.username === username)) return toast('Choose a new username and password.', true)
    list.push({username, password}); localStorage.setItem('packetscope-users', JSON.stringify(list)); modal.close(); toast('User added.')
  }
  document.querySelectorAll('.remove-user').forEach(button => button.onclick = () => {
    const next = list.filter(user => user.username !== button.dataset.user)
    localStorage.setItem('packetscope-users', JSON.stringify(next)); modal.close(); users()
  })
}

function period(tag) {
  if (tag === 'AllDates') return 'All dates'
  if (!tag) return 'Custom report'
  const [start, end] = tag.split('_to_')
  if (!end) return dateText(start)
  if (start === 'start') return 'Through ' + dateText(end)
  if (end === 'end') return 'From ' + dateText(start)
  return `${dateText(start)} – ${dateText(end)}`
}

function deviceName(device) {
  if (device === 'Multiple-device') return 'Multiple devices'
  if (device === 'Unknown-device') return 'Unknown device'
  return device || 'Other reports'
}

function toast(message, isError=false) {
  const el = $('#toast')
  el.classList.toggle('error', isError)
  el.textContent = message
  el.hidden = false
  clearTimeout(toastTimer)
  toastTimer = setTimeout(() => el.hidden = true, isError ? 8500 : 4000)
}

async function api(path, body) {
  const options = body == null ? {} : {
    method:'POST', headers:{'X-PacketScope':'1'}, body:body instanceof File ? body : JSON.stringify(body)
  }
  let response
  try {
    response = await fetch('/api/' + path, options)
    $('#connection').classList.remove('offline')
  } catch {
    $('#connection').classList.add('offline')
    throw Error('Could not reach PacketScope. Check that the local server is running.')
  }
  const result = await response.json()
  if (!response.ok) throw Error(result.error || 'The request failed.')
  return result
}

function preferences() {
  return {...state.library.config, ...JSON.parse(localStorage.getItem('report-options') || '{}')}
}

function noReport() {
  return `<section class="empty panel">${icon('file-chart-column')}<h2>No reports yet</h2>
    <p>Select raw files to create your first data consistency report.</p>${newButton()}</section>`
}

function search(label, id) {
  return `<label class="search">${icon('search')}<input id="${id}" type="search" aria-label="${label}" placeholder="${label}"></label>`
}

function dropdown(id, label, options, current, leadingIcon) {
  return `<label class="dropdown">${leadingIcon ? icon(leadingIcon) : ''}
    <select id="${id}" aria-label="${label}">
      ${options.map(([value,text]) => `<option value="${esc(value)}"${selected(current === value)}>${esc(text)}</option>`).join('')}
    </select>${icon('chevron-down')}</label>`
}

function overviewTitle(report) {
  const books = state.library.reports
  const book = books.find(item => item.name === report.filename)
  const device = book?.device || ''
  const devices = [...new Set(books.map(item => item.device))].map(d => [d, deviceName(d)])
  const same = books.filter(item => item.device === device)
  const days = same.map(entry => {
    const duplicate = same.some(other => other !== entry && other.period === entry.period)
    return [entry.name, period(entry.period) + (duplicate ? ` · ${entry.modified.slice(11,19)}` : '')]
  })
  const networkSwitch = ['2G','4G'].map(network => `
    <button type="button" data-network="${network}" aria-pressed="${report.network === network}">${network}</button>`).join('')
  return `<div class="heading overview-heading"><div>
    <div class="title-row"><h1>Data consistency</h1>
      <div class="network-switch" role="group" aria-label="Network">${networkSwitch}</div>
    </div>
    <div class="meta">
      ${dropdown('device','Device IMEI',devices,device,'cpu')}<i></i>
      ${dropdown('date','Report date',days,report.filename,'calendar-days')}
    </div></div>
    <div class="actions">
      ${report.network && report.imeis.length === 1 ? `<a class="btn" href="${pdfLink(report)}" download>${icon('file-down')}${report.network} PDF</a><a class="btn" href="${pngLink(report)}" download>${icon('image')}${report.network} PNG</a>` : ''}
      <a class="btn" href="${download(report.filename)}" download>${icon('download')}Excel</a>${newButton()}</div></div>`
}

function switchNetwork(network) {
  // A network is a report choice, independent of the device in the open workbook.
  state.report.network = network
  chartObserver?.disconnect()
  renderOverview()
}

function cards(report, trend) {
  const previous = trend.at(-2)
  return metrics.map(m => {
    const total = report.datasets.reduce((sum, d) => sum + d.counts[m.key], 0)
    let comparison = ''
    if (previous && previous[m.key] > 0) {
      const delta = (total - previous[m.key])/previous[m.key]*100
      const arrow = delta > 0 ? 'arrow-up-right' : 'arrow-down-right'
      comparison = `<span class="change ${delta < 0 ? 'negative' : ''}">${delta ? icon(arrow) : ''}${Math.abs(delta).toFixed(1)}%</span>
        <span>vs ${dayLabel(previous.date)}</span>`
    }
    return `<div class="panel metric" style="--accent:${m.color}">
      <div class="metric-title"><span class="tile">${icon(m.icon)}</span>${m.title}</div>
      <strong>${number(total)}</strong>
      ${sparkline(trend.slice(-14).map(point => point[m.key]),m.key,m.color)}
      ${comparison ? `<div class="compare">${comparison}</div>` : ''}
    </div>`
  }).join('')
}

function ipDonut(report) {
  const counts = report.datasets.map(d => d.counts.unique)
  const total = counts.reduce((sum,n) => sum+n, 0)
  return `<section class="panel breakdown"><h2>Packets by IP</h2>
    <div class="distribution">${donut(counts)}
      <div class="legend">${report.datasets.map((d,i) => `
        <button class="ip-label" data-ip="${i}" title="${esc(d.name)} · ${number(counts[i])} packets">
          ${dot(i)}<span>${esc(source(d))}</span><b>${total ? (counts[i]/total*100).toFixed(1)+'%' : '—'}</b>
        </button>`).join('')}
      </div>
    </div></section>`
}

function chartPanel() {
  const history = state.trend.length > 1
  return `<section class="panel volume">
    <div class="section-head"><h2>${history ? 'Packet volume' : 'Packet counts'}</h2>
    ${history ? dropdown('range','Report history length',[7,14,30].map(n=>[n,`Last ${n} reports`]),state.range) : ''}</div>
    <div class="chart-series"><span class="dot" style="background:${state.metric.color}"></span>
      ${dropdown('metric','Volume metric',metrics.map(m=>[m.key,m.title]),state.metric.key)}
    </div>
    <div id="plot"></div>
  </section>`
}

function drawChart() {
  const plot = $('#plot')
  const {key,color} = state.metric
  if (state.trend.length > 1) {
    volumeChart(plot, state.trend.slice(-state.range), key, color, openReport)
  } else {
    const ds = state.report.datasets
    const max = Math.max(...ds.map(d=>d.counts[key]),1)
    plot.innerHTML = `<div class="bars">${ds.map((d,i) => `
      <button data-ip="${i}"><span>${esc(source(d))}</span><i style="width:${d.counts[key] / max * 100}%;background:${color}"></i><b>${number(d.counts[key])}</b></button>`).join('')}</div>`
  }
}

const columns = [
  ['Source', d => source(d)], ['Total packets', d => d.counts.unique],
  ['Live', d => d.counts.live], ['History', d => d.counts.history], ['Alerts', d => d.counts.alert],
  ['Missing', d => d.loss.unrecovered], ['Net loss', d => d.loss.net_loss], ['Status', d => d.status]
]

function statusBadge(d) {
  const map = {
    'LOSS DETECTED':['loss','Loss detected'], 'CONSISTENT':['good','Consistent'],
    'CONSISTENT (with warnings)':['warn','Warnings']
  }
  const [style, text] = map[d.status] || ['unknown','Undetermined']
  return `<span class="badge ${style}" title="${esc(d.status_reasons.join(', '))}"><i></i>${text}</span>`
}

function ipTable() {
  const searchTerm = $('#ip-search').value.toLowerCase()
  const ds = state.report.datasets
  const timingOnly = ds.every(d => d.frame.unique_frames == null)
  const rows = ds.filter(d => `${d.ip || ''} ${d.name} ${d.imeis.join(' ')}`.toLowerCase().includes(searchTerm))
  const {sort, ascending} = state
  if (sort !== null) {
    const value = columns[sort][1]
    rows.sort((a,b) => {
      const x = value(a), y = value(b)
      if (x == null || y == null) return Number(x == null) - Number(y == null)
      return (ascending ? 1 : -1) * (typeof x === 'number' ? x-y : x.localeCompare(y,'en',{numeric:true}))
    })
  }
  $('#ip-table').innerHTML = `<thead><tr>${columns.map(([label], i) => `
    <th><button data-sort="${i}">${label === 'Status' && timingOnly ? 'Timing status' : label}${icon(sort === i ? (ascending ? 'arrow-up':'arrow-down') : 'arrow-up-down')}</button></th>`).join('')}<th></th></tr></thead>
    <tbody>${rows.map(d => {
      const i = ds.indexOf(d)
      return `<tr data-ip="${i}"><td><button class="link-cell" data-ip="${i}" title="${esc(d.name)}">${dot(i)}${esc(source(d))}</button></td>
        <td>${number(d.counts.unique)}</td><td>${number(d.counts.live)}</td>
        <td>${number(d.counts.history)}</td><td>${number(d.counts.alert)}</td>
        <td>${number(d.loss.unrecovered)}</td><td>${pct(d.loss.net_loss)}</td>
        <td>${statusBadge(d)}</td><td>${icon('chevron-right')}</td></tr>`
    }).join('') || '<tr><td colspan="9">No matching sources.</td></tr>'}</tbody>`
}

function renderOverview() {
  const report = state.report
  page.innerHTML = `${overviewTitle(report)}
    ${report.datasets.every(d => d.counts.unique === 0) ? '<p class="no-data">No packets matched this report. Check the input format and selected dates.</p>' : ''}
    <div class="metrics">${cards(report,state.trend)}</div>
    <div class="plots">${chartPanel()}${ipDonut(report)}</div>
    <section class="panel table-panel">
      <div class="section-head"><h2>IP summary</h2>${search('Search IP…','ip-search')}</div>
      <div class="scroll"><table id="ip-table"></table></div>
    </section>`
  document.querySelectorAll('[data-network]').forEach(button => {
    button.onclick = () => switchNetwork(button.dataset.network)
  })
  $('#device').onchange = event => {
    const choices = state.library.reports.filter(r => r.device === event.target.value)
    const active = state.library.reports.find(r => r.name === report.filename)
    openReport((choices.find(r => r.period === active?.period) || choices[0]).name)
  }
  $('#date').onchange = event => openReport(event.target.value)
  $('#ip-search').oninput = ipTable
  ipTable()
  $('#metric').onchange = event => {
    state.metric = metrics.find(m => m.key === event.target.value)
    $('.chart-series .dot').style.background = state.metric.color
    drawChart()
  }
  if ($('#range')) $('#range').onchange = event => {
    state.range = Number(event.target.value)
    drawChart()
  }
  chartObserver = new ResizeObserver(drawChart)
  chartObserver.observe($('#plot'))
}

function openReport(name) {
  if (state.report?.filename === name && view() === 'overview') return
  state.selected = name
  if (view() !== 'overview') location.hash = 'overview'
  else render()
}

function openDialog(title, body, kind='') {
  modal.className = kind
  modal.innerHTML = `<div class="dialog-head"><h2 id="dialog-title">${esc(title)}</h2>
    <button class="icon-btn" data-action="close" aria-label="Close">${icon('x')}</button></div>${body}`
  modal.showModal()
  modal.scrollTop = 0
}

function stats(pairs) {
  return `<dl>${pairs.map(([label, value]) =>
    `<div><dt>${esc(label)}</dt><dd>${esc(value ?? 'N/A')}</dd></div>`).join('')}</dl>`
}

function showIp(index) {
  const d = state.report.datasets[index]
  const {loss, counts, processing, frame} = d
  const points = [
    ['Total packets',number(counts.unique)],['Expected live slots',number(loss.expected)],
    ['Missing after recovery',number(loss.unrecovered)],['Net packet loss',pct(loss.net_loss)],
    ['First packet',timestamp(d.first)],['Last packet',timestamp(d.last)],
    ['Duplicates',number(counts.duplicates)],['Packets with clock errors',number(counts.wrong_clock)],
  ]
  const types = d.types.map(t => `<tr><td>${esc(t.type)}</td><td>${esc(t.id ?? '—')}</td>
    <td>${esc(t.description || t.kind)}</td><td>${number(t.live)}</td><td>${number(t.history)}</td></tr>`)
  const segments = d.segments.map(s => `<tr><td>${esc(s.ip || s.source)}</td><td>${esc(s.state)}</td>
    <td>${timestamp(s.start)}</td><td>${timestamp(s.end)}</td><td>${number(s.expected)}</td>
    <td>${number(s.received)}</td><td>${number(s.missing)}</td></tr>`)
  const extra = frame.unique_frames != null
  openDialog(d.name,`<div class="dialog-body details">
    <div class="detail-status">${statusBadge(d)} <span>${esc([d.protocol, ...d.imeis, state.report.timezone].filter(Boolean).join(' · '))}</span></div>
    ${d.status_reasons.length ? `<p>${esc(d.status_reasons.join('. '))}</p>` : ''}
    ${stats(points)}
    ${extra ? `<h3>Loss checks</h3>${stats([
      ['Live slots missed',number(loss.missing)],['Live loss',pct(loss.loss)],['History recovered',number(loss.recovered)],
      ['Alert or health coverage',number(loss.covered)],['Wrong clock coverage',number(loss.wrong_clock)],
      ['Frame numbers missing',number(frame.missing)],['Frame loss',pct(frame.loss)]
    ])}` : '<p>This summary workbook omits the frame counter and recovery details. Include detailed sheets to save them on future runs.</p>'}
    ${[loss.reason,frame.reason,...d.warnings].filter(Boolean).map(t => `<p>${esc(t)}</p>`).join('')}
    <details><summary>Source file records</summary>${stats([['All records',number(processing.total_records)],
      ['Parsed',number(processing.parsed)],['Invalid',number(processing.invalid)],['Skipped',number(processing.skipped)],
      ['Outside period',number(processing.filtered_out)],['Unclassified in period',number(counts.unclassified)]])}</details>
    ${types.length ? `<details><summary>Packet types (${types.length})</summary><p>Live and history columns include each alert’s own flag.</p>
      <div class="scroll"><table><thead><tr><th>Type</th><th>ID</th><th>Description</th><th>Live</th><th>History</th></tr></thead><tbody>${types.join('')}</tbody></table></div></details>` : ''}
    ${segments.length ? `<details><summary>Operating intervals (${segments.length})</summary>
      <div class="scroll"><table><thead><tr><th>IP</th><th>State</th><th>Start</th><th>End</th><th>Expected</th><th>Received</th><th>Missing</th></tr></thead><tbody>${segments.join('')}</tbody></table></div></details>` : ''}
    </div>`, 'drawer')
}

function renderReports() {
  const books = state.library.reports
  const devices = [...new Set(books.map(r => r.device))]
  state.page = 0
  page.innerHTML = `<div class="heading"><div><h1>Reports</h1><p>${books.length} saved workbooks</p></div>
      <div class="actions">${refreshButton}${newButton()}</div></div>
    <section class="panel table-panel"><div class="section-head">
      ${search('Search reports…','book-search')}
      <div class="actions">
        ${dropdown('book-network','Filter by network',[['all','All networks'],['2G','2G'],['4G','4G']],'all','radio')}
        ${dropdown('book-device','Filter by device',[['all','All devices'],...devices.map(d=>[d,deviceName(d)])],'all','cpu')}
      </div>
    </div><div class="scroll"><table><thead><tr><th>Report period</th><th>Network</th><th>Device IMEI</th><th>Saved</th><th>File size</th><th></th></tr></thead>
    <tbody id="book-list"></tbody></table></div><div id="pagination"></div></section>`
  $('#book-search').oninput = $('#book-device').onchange = $('#book-network').onchange = () => {
    state.page = 0
    reportRows()
  }
  reportRows()
}

function reportRows() {
  const term = $('#book-search').value.toLowerCase()
  const device = $('#book-device').value
  const network = $('#book-network').value
  const books = state.library.reports.filter(r => (device === 'all' || device === r.device) &&
    (network === 'all' || r.network === network) &&
    [r.name, r.network, r.device, period(r.period)].join(' ').toLowerCase().includes(term))
  const first = state.page * 12
  $('#book-list').innerHTML = books.slice(first,first+12).map(book => `
    <tr data-book="${esc(book.name)}">
      <td><button class="link-cell" title="${esc(book.name)}">${icon('file-spreadsheet')}${esc(period(book.period))}</button></td>
      <td>${esc(book.network || '—')}</td>
      <td>${esc(deviceName(book.device))}</td><td>${timestamp(book.modified)}</td><td>${size(book.size)}</td>
      <td><a class="icon-btn" aria-label="Download ${esc(book.name)}" href="${download(book.name)}" download>${icon('download')}</a></td>
    </tr>`).join('') || '<tr><td colspan="6">No matching reports.</td></tr>'
  $('#pagination').innerHTML = books.length ? `
    <span>${first+1}–${Math.min(first+12,books.length)} of ${books.length}</span>
    <button class="icon-btn" aria-label="Previous page" data-page="-1"${first ? '' : ' disabled'}>${icon('chevron-left')}</button>
    <button class="icon-btn" aria-label="Next page" data-page="1"${first+12 >= books.length ? ' disabled':''}>${icon('chevron-right')}</button>` : ''
}

function renderFiles() {
  const files = state.library.files
  page.innerHTML = `<div class="heading"><div><h1>Raw data</h1><p>${esc(state.library.config.input)}</p></div>
    <div class="actions">${refreshButton}${newButton()}</div></div>
    <button class="drop" data-action="upload">${icon('upload')}<b>Drop files here or click to upload</b>
      <span>Excel, TXT, LOG, CSV or TSV · Saved to the input folder</span></button>
    <section class="panel table-panel">
      <div class="section-head"><h2>Input files (${files.length})</h2></div>
      <div class="scroll"><table><thead><tr><th>File name</th><th>Type</th><th>Modified</th><th>File size</th><th></th></tr></thead>
      <tbody>${files.map(file=>`<tr>
        <td><div class="link-cell">${fileIcon(file.name)}${esc(file.name)}</div></td>
        <td>${esc(file.name.split('.').at(-1).toUpperCase())}</td><td>${timestamp(file.modified)}</td><td>${size(file.size)}</td>
        <td><div class="actions"><button class="text-btn" data-file="${esc(file.name)}">Create report ${icon('chevron-right')}</button>
          <button class="text-btn remove-file" data-remove="${esc(file.name)}" aria-label="Remove ${esc(file.name)}">${icon('x')}Remove</button></div></td>
        </tr>`).join('') || '<tr><td colspan="5">The input folder is empty.</td></tr>'}</tbody>
      </table></div></section>`
  const drop = $('.drop')
  drop.ondragover = event => {
    event.preventDefault()
    drop.classList.add('drag')
  }
  drop.ondragleave = () => drop.classList.remove('drag')
  drop.ondrop = event => {
    event.preventDefault()
    drop.classList.remove('drag')
    upload([...event.dataTransfer.files])
  }
}

function confirmRemoval(name) {
  const file = state.library.files.find(item => item.name === name)
  openDialog('Remove input file?', `<form id="remove-input"><div class="dialog-body">
    <p>Move <strong>${esc(name)}</strong> to <b>input/removed</b>?</p>
    <p>Existing reports will stay available. To restore the file, move it back to ${esc(state.library.config.input)}.</p>
    </div>${formActions('Remove file')}</form>`)
  $('#remove-input').onsubmit = async event => {
    event.preventDefault()
    modal.close()
    try {
      await api('files/remove', file)
      if (state.uploaded) {
        state.uploaded = state.uploaded.filter(item => item !== name)
        if (!state.uploaded.length) state.uploaded = null
      }
      toast(name + ' moved to input/removed.')
    } catch (error) {
      toast(error.message, true)
    }
    await render(true)
  }
}

function fileIcon(name) {
  return icon(/\.xlsx?m?$/i.test(name) ? 'file-spreadsheet' : 'file-text')
}

function fileOptions(names) {
  const files = state.library.files
  return files.map(file => `<label class="choice">
    <input type="checkbox" name="files" value="${esc(file.name)}"${checked(names.includes(file.name))}>
    ${fileIcon(file.name)}<span>${esc(file.name)}</span><small>${size(file.size)}</small>
  </label>`).join('') || '<p>Upload a raw file to begin.</p>'
}

function optionsFields(opts) {
  return `<label class="field">Time zone<select name="timezone">
    <option value="IST"${selected(opts.timezone === 'IST')}>IST (UTC+05:30)</option>
    <option value="UTC"${selected(opts.timezone === 'UTC')}>UTC</option>
    </select></label>
    <label class="choice"><input name="merge" type="checkbox"${checked(opts.merge)}>Merge files into one dataset</label>
    <label class="choice"><input name="details" type="checkbox"${checked(opts.details)}>Include detailed Excel sheets</label>`
}

function formActions(label) {
  return `<div class="dialog-actions"><button type="button" data-action="close">Cancel</button>
    <button class="primary" type="submit">${label}</button></div>`
}

function readOptions(form) {
  const data = new FormData(form)
  return {timezone:data.get('timezone'), merge:data.has('merge'), details:data.has('details')}
}

function settings() {
  const {input,output,intervals} = state.library.config
  openDialog('Report settings',`<form id="settings"><div class="dialog-body">
    <h3>Defaults for this browser</h3>${optionsFields(preferences())}
    <h3>Project configuration</h3>
    ${stats([['Input folder',input],['Report folder',output],
      ...Object.entries(intervals).map(([mode,value])=>[mode,typeof value === 'object' ?
        Object.entries(value).map(([ip,n])=>ip+' · '+n+'s').join(', ') : value+'s'])])}
    <p>The Python analyzer reads operating intervals from config.json.</p>
    </div>${formActions('Save defaults')}</form>`)
  $('#settings').onsubmit = event => {
    event.preventDefault()
    localStorage.setItem('report-options',JSON.stringify(readOptions(event.target)))
    modal.close()
    toast('Report defaults saved.')
  }
}

function help() {
  openDialog('Using PacketScope',`<div class="dialog-body help">
    <h3>Choose a network</h3>
    <p>Choose 2G or 4G to create a PDF from the open workbook. New report uses your selection and reads the IMEI from the files you choose.</p>
    <h3>Generate a report</h3>
    <p>Choose New report, select files or upload logs, then pick a date or range. The Python analyzer saves one workbook in ${esc(state.library.config.output)}. Large files can take several minutes.</p>
    <h3>Compare reports</h3><p>Switch devices and dates below the title. The chart shows the latest saved run for each available day on the selected device. Select a point to open that report. Cards compare with the preceding report date.</p>
    <h3>Read the totals</h3><p>Each unique packet counts once. The live and history cards exclude alerts. Excel also groups alerts by their live or history flag. A file can include unclassified packets.</p>
    <h3>Understand packet loss</h3><p>Net loss is the share of expected live slots still missing after coverage by history, alerts, health packets or clock corrections. A frame number gap can independently trigger a loss status.</p>
    <p>Open any IP for its recorded checks. “Timing status” uses the saved timing and record checks. “Status” also checks frame numbers. Enable detailed sheets to retain the frame counts and recovery data.</p></div>`)
}

function newReport(fileName, network = state.report?.network || '') {
  if (state.job) return toast('A report is already running. Follow its progress above.')
  const opts = preferences()
  const date = state.uploaded ? '' : state.report?.date_from || state.library.reports.find(r=>r.period.length === 10)?.period || ''
  const names = fileName ? [fileName] : state.uploaded || state.library.files.map(f=>f.name)
  openDialog('New report',`<form id="new-form"><div class="dialog-body">
    <div class="network-field">
      <h3>Network</h3>
      <div class="network-switch" role="radiogroup" aria-label="Report network">
        ${['','2G','4G'].map(value => `<label><input type="radio" name="network" value="${value}"${checked(network === value)}><span>${value || 'All'}</span></label>`).join('')}
      </div>
    </div>
    <p class="network-hint">The IMEI is read from the selected files. Choose 2G or 4G for a network report.</p>
    <div id="port-fields" class="port-fields"><h3>IP and port mapping</h3><p class="network-hint">Change the ports for this report only.</p>
      ${['IP1','IP2','IP3','IP4','IP5','IP6'].map(ip => `<label class="field"><span>${ip}${ip === 'IP2' ? ' · EMG server' : ''}</span><input name="port-${ip}" placeholder="${ip === 'IP2' ? 'Enter EMG server port' : 'Port or MVT/port'}"></label>`).join('')}
      <label class="field"><span>EMG server IP</span><select name="emg_ip"><option value="">None</option>${['IP1','IP2','IP3','IP4','IP5','IP6'].map(ip => `<option value="${ip}">${ip}</option>`).join('')}</select></label>
    </div>
    <div class="section-head"><h3>Raw files</h3><div class="actions">
      <button type="button" class="text-btn" id="select-all">Select all</button>
      <button type="button" class="text-btn" data-action="upload">${icon('upload')}Upload</button></div></div>
    <div id="file-options">${fileOptions(names)}</div>
    <p>Uploads are saved to ${esc(state.library.config.input)}.</p>
    <div class="form-grid"><label class="field">Report period<select name="period">
      <option value="day">Single date</option><option value="range">Date range</option>
      <option value="all"${selected(!date)}>All dates</option></select></label>
      <label class="field" id="from-field"><span>Date</span><input type="date" name="start" value="${esc(date)}"></label>
      <label class="field" id="to-field">End date<input type="date" name="end" value="${esc(date)}"></label>
    </div>${optionsFields(opts)}<p id="form-error" role="alert"></p></div>
    ${formActions('Generate report')}</form>`)
  const form = $('#new-form')
  const {period, start, end} = form.elements
  const portFields = $('#port-fields')
  const togglePorts = () => { portFields.hidden = !form.elements.network.value }
  form.querySelectorAll('[name=network]').forEach(input => input.onchange = togglePorts)
  togglePorts()
  form.addEventListener('change', event => {
    if (['period','start','end'].includes(event.target.name)) form.dataset.dateEdited = 'true'
  })
  period.onchange = () => {
    $('#from-field').hidden = period.value === 'all'
    $('#from-field span').textContent = period.value === 'day' ? 'Date' : 'Start date'
    $('#to-field').hidden = period.value !== 'range'
    start.required = period.value !== 'all'
    end.required = period.value === 'range'
    end.min = start.value
  }
  start.onchange = () => {
    end.min = start.value
    if (end.value < start.value) end.value = start.value
  }
  period.onchange()
  $('#select-all').onclick = () => {
    const select = !!$('#file-options input:not(:checked)')
    form.querySelectorAll('[name=files]').forEach(input=>input.checked = select)
    updateSelection()
  }
  $('#file-options').onchange = updateSelection
  updateSelection()
  form.onsubmit = async event => {
    event.preventDefault()
    const data = new FormData(form)
    const files = data.getAll('files')
    const from = period.value === 'all' ? null : start.value
    const to = period.value === 'range' ? end.value : from
    const submit = form.querySelector('[type=submit]')
    submit.disabled = true
    try {
      const selectedNetwork = data.get('network') || null
      const ports = {}
      if (selectedNetwork) ['IP1','IP2','IP3','IP4','IP5','IP6'].forEach(ip => { const value = data.get('port-'+ip); if (value) ports[ip] = value })
      const job = await api('reports',{files, network:selectedNetwork, ports, emg_ip:data.get('emg_ip') || null, ...readOptions(form), date_from:from, date_to:to})
      modal.close()
      followJob(job)
    } catch (error) {
      $('#form-error').textContent = error.message
      submit.disabled = false
    }
  }
}

function updateSelection() {
  $('#select-all').textContent = $('#file-options input:not(:checked)') ? 'Select all' : 'Clear all'
  $('#select-all').disabled = !$('#file-options input')
  $('#new-form [type=submit]').disabled = state.loading || !$('#file-options input:checked')
}

async function upload(files) {
  if (!files.length || state.loading) return
  const form = modal.open ? $('#new-form') : null
  const names = form?.dataset.uploaded ? new FormData(form).getAll('files') : []
  const errors = []
  state.loading = true
  if (form) form.querySelector('[type=submit]').disabled = true
  try {
    for (const file of files) {
      toast('Uploading ' + file.name + '…')
      try {
        const existing = new Set(state.library.files.map(f => f.name.toLowerCase()))
        let name = file.name
        let copy = 2
        while (existing.has(name.toLowerCase())) {
          const ext = file.name.lastIndexOf('.')
          name = file.name.slice(0,ext) + ' (' + copy++ + ')' + file.name.slice(ext)
        }
        const saved = await api('files'+query(name),file)
        names.push(saved.name)
      } catch (error) {
        errors.push(error.message)
      }
    }
    state.library = await api('library')
    if (names.length) state.uploaded = names
    if (form && form.isConnected && modal.open) {
      form.dataset.uploaded = 'true'
      $('#file-options').innerHTML = fileOptions(names)
      if (names.length && !form.dataset.dateEdited) {
        form.elements.period.value = 'all'
        form.elements.period.onchange()
      }
      $('#form-error').textContent = errors.join(' ')
    }
    if (view() === 'files') renderFiles()
    toast(errors.join(' ') || `${files.length} file${files.length===1?'':'s'} uploaded.`, !!errors.length)
  } catch (error) {
    toast(error.message,true)
  } finally {
    state.loading = false
    if ($('#new-form')) updateSelection()
  }
}

async function followJob(job) {
  if (state.job) return
  state.job = true
  const el = $('#job')
  el.hidden = false
  try {
    while (job.state === 'running') {
      el.innerHTML = `<span class="spinner"></span>${esc(job.message)}…<button class="stop-job" data-action="stop-job">Stop</button>`
      await new Promise(resolve=>setTimeout(resolve,1500))
      job = await api('job')
    }
    if (job.state !== 'done') throw Error(job.message || 'The report was interrupted.')
    state.library = await api('library')
    openReport(job.filename)
    toast('Your Excel report is ready.')
  } catch (error) {
    toast(error.message,true)
  } finally {
    el.hidden = true
    state.job = false
  }
}

async function render(refresh=false) {
  const request = ++requestId
  chartObserver?.disconnect()
  if (modal.open) modal.close()
  const current = view()
  document.querySelectorAll('nav a').forEach(link => {
    if (link.hash === '#' + current) {
      link.setAttribute('aria-current','page')
      document.title = 'PacketScope · ' + link.textContent
    } else link.removeAttribute('aria-current')
  })
  window.scrollTo(0,0)
  try {
    if (!state.library || refresh) {
      state.library = await api('library')
      if (state.library.job.state === 'running') followJob(state.library.job)
    }
    if (request !== requestId) return
    if (current === 'files') return renderFiles()
    if (current === 'reports') return renderReports()
    const books = state.library.reports
    if (!books.length) {
      page.innerHTML = noReport()
      return
    }
    const name = books.find(r=>r.name === state.selected)?.name || books[0].name
    if (state.report?.filename !== name || refresh) {
      if (state.report) page.classList.add('loading')
      const [report, trend] = await Promise.all([api('report'+query(name)),api('trend'+query(name)).catch(()=>[])])
      if (request !== requestId) return
      state.selected = name
      state.report = report
      state.trend = trend.at(-1)?.name === name ? trend : []
    }
    renderOverview()
  } catch (error) {
    if (request !== requestId) return
    page.innerHTML = `<div class="empty panel">${icon('circle-alert')}<h2>Couldn’t open the workspace</h2>
      <p>${esc(error.message)}</p><div class="actions">${refreshButton}<a class="btn" href="#reports">All reports</a></div></div>`
  } finally {
    if (request === requestId) page.classList.remove('loading')
  }
}

const actions = {
  new: () => newReport(), settings, help, users, logout: () => { sessionStorage.clear(); location.reload() }, 'stop-job': async () => { try { await api('job/stop', {}) } catch (error) { toast(error.message, true) } }, close: () => modal.close(),
  refresh: () => render(true), upload: () => picker.click()
}

document.addEventListener('click', event => {
  if (event.target.closest('a')) return
  const el = event.target.closest('[data-action],[data-file],[data-remove],[data-ip],[data-sort],[data-book],[data-page]')
  if (!el) return
  if (el.dataset.remove) return confirmRemoval(el.dataset.remove)
  const {action,file,ip,sort,book,page} = el.dataset
  if (!state.library && !['close','refresh'].includes(action)) return
  if (action) actions[action]()
  if (file) newReport(file)
  if (ip != null) showIp(Number(ip))
  if (sort != null) {
    state.ascending = state.sort !== Number(sort) || !state.ascending
    state.sort = Number(sort)
    ipTable()
  }
  if (book) openReport(book)
  if (page) {
    state.page += Number(page)
    reportRows()
    window.scrollTo(0,0)
  }
})
picker.onchange = () => {
  upload([...picker.files])
  picker.value = ''
}
modal.onclick = event => {
  if (event.target !== modal) return
  const {left,top,right,bottom} = modal.getBoundingClientRect()
  if (event.clientX < left || event.clientX > right || event.clientY < top || event.clientY > bottom) modal.close()
}
window.onhashchange = () => render()
if (login()) render()
