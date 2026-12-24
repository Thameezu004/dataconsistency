const palette = ['#3965f6', '#13b79d', '#9061f6', '#ffa32c', '#f0698a', '#079cda', '#718097']
const number = value => value == null ? 'N/A' : value.toLocaleString('en-US')
const dayLabel = iso => new Date(iso + 'T00:00:00').toLocaleDateString('en-US', { month: 'short', day: 'numeric' })

// Use horizontal tangents at peaks so curves never overshoot the measured values.
function curve(points) {
  const slopes = points.map((p, i) => {
    if (i === 0 || i === points.length - 1) return 0
    const a = p.y - points[i - 1].y
    const b = points[i + 1].y - p.y
    return a * b > 0 ? (2 * a * b) / (a + b) : 0
  })
  let path = `M${points[0].x},${points[0].y}`
  for (let i = 1; i < points.length; i++) {
    const previous = points[i - 1]
    const current = points[i]
    const gap = (current.x - previous.x) * 0.38
    path += `C${previous.x + gap},${previous.y + slopes[i-1] * 0.38}
               ${current.x - gap},${current.y - slopes[i] * 0.38} ${current.x},${current.y}`
  }
  return path
}

function gradient(id, color, opacity) {
  return `<linearGradient id="${id}" x1="0" y1="0" x2="0" y2="1">
    <stop offset="0%" stop-color="${color}" stop-opacity="${opacity}"/>
    <stop offset="100%" stop-color="${color}" stop-opacity="0.015"/>
  </linearGradient>`
}

function sparkline(values, key, color) {
  if (values.length < 2) return ''
  const low = Math.min(...values)
  const range = Math.max(...values) - low
  const points = values.map((value, i) => ({
    x: i * 120 / (values.length - 1),
    y: range ? 38 - (value - low) / range * 32 : 24
  }))
  const path = curve(points)
  return `<svg class="spark" viewBox="0 0 120 50" preserveAspectRatio="none" aria-hidden="true">
    <defs>${gradient(key, color, .2)}</defs>
    <path d="${path}V50H0Z" fill="url(#${key})"/>
    <path d="${path}" stroke="${color}" stroke-width="2" stroke-linecap="round" fill="none" vector-effect="non-scaling-stroke"/>
  </svg>`
}

function scale(values) {
  const min = Math.min(...values)
  const max = Math.max(...values)
  const range = Math.max(max - min, max * .18, 4)
  const base = 10 ** Math.floor(Math.log10(range / 4))
  const factor = [1, 1.5, 2, 2.5, 3, 4, 5, 6, 8, 10].find(v => v * base >= range / 4)
  const step = Math.ceil(factor * base)
  const low = Math.max(0, Math.floor((min - step * .25) / step) * step)
  const ticks = Math.max(3, Math.ceil((max - low + step * .15) / step))
  return { low, step, ticks }
}

function volumeChart(host, history, key, color, onSelect) {
  const width = host.clientWidth
  const height = host.clientHeight
  if (!width || !height || !history.length) return
  const values = history.map(p => p[key])
  const { low, step, ticks } = scale(values)
  const left = 46, top = 13, right = width - 24, bottom = height - 32
  const y = value => bottom - (bottom - top) * (value - low) / (step * ticks)
  const points = history.map((p, index) => ({
    x: history.length === 1 ? (right + left) / 2 : left + index * (right - left) / (history.length - 1),
    y: y(p[key]), label: dayLabel(p.date)
  }))
  const grid = Array.from({length: ticks + 1}, (_, i) => {
    const value = low + i * step
    const label = value >= 1000 ? `${+(value / 1000).toFixed(2)}k` : value
    return `<line x1="${left}" y1="${y(value)}" x2="${right}" y2="${y(value)}" stroke="#e2e7ef" stroke-dasharray="4 4"/>
      <text x="${left - 14}" y="${y(value)+4}" text-anchor="end">${label}</text>`
  })
  const path = curve(points)
  const last = points.length - 1
  const stride = Math.max(1, Math.ceil(57 * last / (right - left)))
  const count = Math.max(2, Math.floor(last / stride) + 1)
  const labels = new Set(Array.from({length: count}, (_, i) => Math.round(i*last/(count-1))))
  host.innerHTML = `<svg width="100%" height="100%" role="img" aria-label="Packet volume by report date">
    <defs>${gradient('area', color, .23)}</defs>
    ${grid.join('')}
    <path d="${path}V${bottom}H${points[0].x}Z" fill="url(#area)"/>
    <path d="${path}" stroke="${color}" stroke-width="3" fill="none" stroke-linejoin="round"/>
    ${points.map((p, i) => `
      ${labels.has(i) ? `<text x="${p.x}" y="${height - 6}" text-anchor="middle">${p.label}</text>` : ''}
      <circle cx="${p.x}" cy="${p.y}" r="${last > 19 ? 2.5 : 3.8}" fill="white" stroke="${color}" stroke-width="2.25"/>`).join('')}
    <g class="guide" visibility="hidden" pointer-events="none">
      <path d="M0 ${top} V${bottom}" stroke="${color}" stroke-dasharray="4 3" opacity=".55"/>
      <circle r="6" fill="${color}" stroke="#fff" stroke-width="2"/>
    </g>
    ${points.map((p, i) => `<circle class="point" cx="${p.x}" cy="${p.y}" r="10" fill="transparent" tabindex="0"
      role="button" aria-label="Open ${p.label}, ${number(values[i])} packets"/>`).join('')}
  </svg><div class="chart-tip" hidden></div>`
  const tip = host.querySelector('.chart-tip')
  const guide = host.querySelector('.guide')
  function show(index) {
    const point = points[index]
    guide.setAttribute('visibility', 'visible')
    guide.setAttribute('transform', `translate(${point.x},0)`)
    guide.querySelector('circle').setAttribute('cy', point.y)
    tip.innerHTML = `${point.label}<strong>${number(values[index])}</strong>`
    tip.hidden = false
    tip.style.left = `${Math.min(width - tip.offsetWidth, Math.max(0, point.x - tip.offsetWidth/2))}px`
    tip.style.top = `${point.y < 65 ? point.y + 16 : point.y - 68}px`
  }
  function hide() {
    tip.hidden = true
    guide.setAttribute('visibility','hidden')
  }
  function nearest(event) {
    const dx = event.clientX - host.getBoundingClientRect().left - left
    return Math.max(0, Math.min(last, Math.round(dx * last / (right-left))))
  }
  host.onpointermove = event => show(nearest(event))
  host.onpointerleave = hide
  host.onclick = event => onSelect(history[nearest(event)].name)
  host.querySelectorAll('.point').forEach((node, i) => {
    node.onfocus = () => show(i)
    node.onblur = hide
    node.onkeydown = e => {
      if (['Enter', ' '].includes(e.key)) {
        e.preventDefault()
        onSelect(history[i].name)
      }
    }
  })
}

function donut(values) {
  const total = values.reduce((a, b) => a + b, 0)
  let position = 0
  const segments = values.map((value, i) => {
    if (!value) return ''
    const share = value / total * 100
    const gap = share < 100 ? Math.min(.55, share * .1) : 0
    const segment = `<circle cx="100" cy="100" r="85" pathLength="100"
      stroke="${palette[i % palette.length]}" stroke-dasharray="${share-gap} 100"
      stroke-dashoffset="${-position-gap/2}" data-ip="${i}"/>`
    position += share
    return segment
  })
  return `<div class="donut">
    <svg viewBox="0 0 200 200" fill="none" stroke-width="28" aria-label="Packets by IP">
      <circle cx="100" cy="100" r="85" stroke="#eef1f6"/>${segments.join('')}
    </svg><div><strong>${number(total)}</strong><span>Total packets</span></div></div>`
}

export { palette, number, dayLabel, sparkline, volumeChart, donut }
