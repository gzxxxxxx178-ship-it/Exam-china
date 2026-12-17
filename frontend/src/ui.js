export const $ = id => document.getElementById(id)
export const categories = {
  CIVIL_SERVICE_NATIONAL:'国家公务员考试', CIVIL_SERVICE_PROVINCE:'省考', PUBLIC_INSTITUTION:'事业单位',
  SOE_STATE_GRID:'国家电网体系', SOE_CENTRAL:'其他央企', SOE_LOCAL:'地方国企',
  SOE_DIRECTORY:'国企目录（待核实）'
}
export const statuses = {
  OPEN:'正在报名', UPCOMING:'即将报名', CLOSED:'报名截止', EXAM:'考试阶段',
  INTERVIEW:'面试阶段', RESULT:'录用公示', FINISHED:'已结束', CANCELLED:'已取消', UNKNOWN:'待核实'
}
const paths = {
  bell:'M5 10a7 7 0 0 1 14 0v4l2 4H3l2-4Zm5 11h4',
  target:'M21 12a9 9 0 1 1-9-9m4 9a4 4 0 1 1-4-4m0 4L22 2m-5 1v4h4',
  upload:'M12 16V3m-5 5 5-5 5 5M4 15v5h16v-5',
  radar:'M12 2a10 10 0 1 0 10 10M12 6a6 6 0 1 0 6 6M12 12l8-8M13.5 12a1.5 1.5 0 1 1-3 0 1.5 1.5 0 0 1 3 0',
  case:'M4 7h16q2 0 2 2v10q0 2-2 2H4q-2 0-2-2V9q0-2 2-2M8 7V5q0-2 2-2h4q2 0 2 2v2M2 12q10 4 20 0M12 13v3',
  database:'M21 6a9 3.5 0 1 1-18 0 9 3.5 0 1 1 18 0v12a9 3.5 0 0 1-18 0V6M3 12a9 3.5 0 0 0 18 0',
  star:'m12 2 3.1 6.2L22 9.3l-5 4.9 1.2 6.9-6.2-3.3-6.2 3.3L7 14.2 2 9.3l6.9-1.1Z',
  calendar:'M5 5h14q2 0 2 2v12q0 2-2 2H5q-2 0-2-2V7q0-2 2-2M8 3v4m8-4v4M3 10h18M8 15h2m4 0h2',
  search:'M18 10.5a7.5 7.5 0 1 1-15 0 7.5 7.5 0 1 1 15 0M16 16l5 5',
  refresh:'M20 10a8 8 0 0 0-14-4L3 9m0-6v6h6M4 14a8 8 0 0 0 14 4l3-3m0 6v-6h-6',
  reset:'M3 4v6h6M3 10a9 9 0 1 1 2 8',
  book:'M12 6Q7 3 2 5v15q5-2 10 1 5-3 10-1V5q-5-2-10 1v15',
  download:'M12 3v12m-5-5 5 5 5-5M4 15v5h16v-5',
  shield:'M12 2 3 6v5q0 7 9 11 9-4 9-11V6ZM8 12l3 3 5-6',
  help:'M22 12a10 10 0 1 1-20 0 10 10 0 1 1 20 0M9 9a3 3 0 1 1 4 3q-1 .5-1 2m0 3v.1',
  left:'M15 6l-6 6 6 6', right:'M9 6l6 6-6 6', close:'M6 6l12 12M6 18 18 6',
  pin:'M20 10q0 5-8 12-8-7-8-12a8 8 0 1 1 16 0M15 10a3 3 0 1 1-6 0 3 3 0 1 1 6 0',
}
export function el(tag, text, cls) {
  const node = document.createElement(tag)
  if (text != null) node.textContent = text
  if (cls) node.className = cls
  return node
}
export function icon(name) {
  const svg=document.createElementNS('http://www.w3.org/2000/svg','svg')
  svg.setAttribute('aria-hidden','true')
  svg.setAttribute('viewBox','0 0 24 24')
  const path=document.createElementNS(svg.namespaceURI,'path')
  path.setAttribute('d', paths[name])
  svg.append(path)
  return svg
}
export function button(label, fn, cls='') {
  const b = el('button',label,cls)
  b.type='button'
  b.onclick=fn
  return b
}
export function link(label,url) {
  if (!/^https?:\/\//i.test(url)) return el('span','本地导入 · 无公开链接','muted')
  const a=el('a',label)
  a.href=url
  a.target='_blank'
  a.rel='noopener noreferrer'
  return a
}
export async function request(path,options) {
  const res=await fetch('/api/'+path,options)
  if (!res.ok) {
    const body=await res.json().catch(()=>null)
    throw new Error(typeof body?.detail==='string'?body.detail:res.status===404?'记录不存在，请刷新数据':'请求失败（'+res.status+'）')
  }
  return res.json()
}
const clock = new Intl.DateTimeFormat('sv-SE',{timeZone:'Asia/Shanghai',dateStyle:'short',timeStyle:'short',hour12:false})
export const stamp = value => {
  if(value==null)return '未公布'
  const text=clock.format(new Date(value))
  return typeof value==='string' && value.includes(':59.999999')?text.slice(0,10):text
}
export const today = () => stamp(Date.now()).slice(0,10)
export function error(reason) {
  $('error').hidden=!reason
  $('error').textContent=reason ? reason.message || String(reason) : ''
}
let timer
export function notify(message) {
  clearTimeout(timer)
  $('notice').textContent=message
  $('notice').hidden=false
  timer=setTimeout(()=>$('notice').hidden=true,2500)
}
export function showDialog(title,...content) {
  $('dialog-title').textContent=title
  $('detail').replaceChildren(...content)
  if(!$('dialog').open) $('dialog').showModal()
  $('dialog').scrollTop=0
}
