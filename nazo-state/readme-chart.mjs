// Render the same in-memory composite as the interactive report after evidence replay.
import {readFileSync, writeFileSync} from 'node:fs';
import {join} from 'node:path';
import {names, summarize, workloads} from './measurements.js';

const folder = process.argv[2];
const rows = JSON.parse(readFileSync(join(folder, 'summary.json'), 'utf8')).filter(r=>!r.supplemental);
const {common, services} = workloads(rows);
if (services.has("nazo020")) names.nazo = "nazo-state 0.1.2";
const points = summarize(rows.filter(row => common.includes(row.case)));
if (!common.length || points.length !== services.size ||
    points.some(p => !Number.isFinite(p.x) || !Number.isFinite(p.y) || p.x <= 0 || p.y <= 0)) {
  throw Error('No complete shared benchmark comparison');
}
const maxLatency = Math.max(...points.map(p => p.y));
const escape = value => value.replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('>', '&gt;');

function chart(zh) {
  const height = 155 + 38 * points.length;
  const title = zh ? 'RESP2 内存性能对比' : 'RESP2 in-memory benchmarks';
  const scope = zh ? `${points.length} 个版本 · ${common.length} 项共同负载`
                   : `${points.length} versions · ${common.length} shared workloads`;
  const note = zh ? '各负载分别以最高吞吐量为 100%、最低 P99 为 1×，再取等权几何平均。'
                  : 'Geometric means across workloads. Each sets peak throughput to 100% and lowest P99 to 1×.';
  const body = points.map(({db, x, y}, i) => {
    const focus = db === (services.has('nazo024') ? 'nazo024' : services.has('nazo023') ? 'nazo023' : services.has('nazo022') ? 'nazo022' : services.has('nazo020') ? 'nazo020' : 'nazo');
    const bar = (left, fraction) =>
      `<rect x="${left}" y="-5" width="194" height="10" rx="5" fill="#e7ecf3"/>
       <rect x="${left}" y="-5" width="${(194 * fraction).toFixed(2)}" height="10" rx="5" fill="${focus ? '#2563eb' : '#8196b0'}"/>`;
    return `<g transform="translate(0 ${111 + 38 * i})" fill="${focus ? '#174dc2' : '#24374d'}" font-weight="${focus ? 700 : 500}">
      ${focus ? '<rect x="12" y="-18" width="776" height="36" rx="7" fill="#edf4ff"/>' : ''}
      <text x="26" y="6">${escape(names[db] ?? db)}</text>
      ${bar(169, x / 100)}<text x="442" y="6" text-anchor="end">${x.toFixed(2)}%</text>
      ${bar(498, y / maxLatency)}<text x="772" y="6" text-anchor="end">${y.toFixed(2)}×</text>
    </g>`;
  }).join('\n');
  return `<svg xmlns="http://www.w3.org/2000/svg" width="800" height="${height}" viewBox="0 0 800 ${height}" role="img" aria-labelledby="title desc">
  <title id="title">${title} · ${scope}</title><desc id="desc">${note}</desc>
  <rect x=".5" y=".5" width="799" height="${height - 1}" rx="14" fill="#fff" stroke="#d6dfea"/>
  <g font-family="Arial, Microsoft YaHei, sans-serif" font-size="17" fill="#41556e" style="font-variant-numeric:tabular-nums">
    <text x="26" y="38" font-size="23" font-weight="700" fill="#142c48">${title}</text>
    <text x="772" y="37" text-anchor="end" font-size="16">${scope}</text>
    <path d="M24 55H776 M24 ${height - 44}H776" stroke="#d9e2ee"/>
    <g font-weight="700" font-size="16">
      <text x="26" y="81">${zh ? '数据库' : 'Database'}</text>
      <text x="169" y="81">${zh ? '吞吐量 ↑ 越高越好' : 'Throughput ↑ higher is better'}</text>
      <text x="498" y="81">${zh ? 'P99 延迟 ↓ 越低越好' : 'P99 latency ↓ lower is better'}</text>
    </g>
    ${body}
    <text x="26" y="${height - 17}" font-size="15">${note}</text>
  </g>
</svg>\n`;
}

writeFileSync(join(folder, 'readme.svg'), chart(false));
writeFileSync(join(folder, 'readme.zh-CN.svg'), chart(true));
