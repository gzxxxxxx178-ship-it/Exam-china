import {$, button, el, error, link, request, stamp, today} from './ui.js'

const names={APPLICATION_WINDOW:'报名', PAYMENT:'缴费', ADMISSION_TICKET:'准考证', WRITTEN_EXAM:'笔试', INTERVIEW:'面试'}
let month='', selected='', entries=[], sequence=0
const pad=n=>String(n).padStart(2,'0')
const dateOf=(y,m,d)=>y+'-'+pad(m)+'-'+pad(d)

function draw(){
  $('month').value=month
  const [year,m]=month.split('-').map(Number)
  const offset=(new Date(year,m-1,1).getDay()+6)%7
  const count=new Date(year,m,0).getDate()
  const grid=$('grid')
  grid.replaceChildren(...Array.from('一二三四五六日',x=>el('span',x,'weekday')))
  for(let i=0;i<offset;i++)grid.append(el('span'))
  for(let d=1;d<=count;d++){
    const day=dateOf(year,m,d)
    const b=button('',()=>{selected=selected===day?'':day;draw()},'day')
    b.setAttribute('aria-pressed',String(day===selected))
    if(day===today())b.classList.add('today')
    b.append(el('strong',d))
    const tags=new Set()
    for(const e of entries){
      if(day===e.start||day===e.end){
        const label=names[e.event_type]+(e.end===day?'截止':e.end?'开始':'')
        if(!tags.has(label)) b.append(el('span',label,'marker '+e.event_type))
        tags.add(label)
      }
    }
    b.setAttribute('aria-label',day+' '+[...tags].join(' '))
    grid.append(b)
  }
  const list=$('agenda')
  const start=selected || month+'-01', end=selected || month+'-'+pad(count)
  const inRange=entries.filter(e=>e.start<=end && (e.end||e.start)>=start)
  const head=el('div',null,'bar')
  head.append(el('h2',selected?selected.slice(5).replace('-',' 月 ')+' 日':'本月日程'))
  if(selected)head.append(button('整月',()=>{selected='';draw()},'plain'))
  list.replaceChildren(head)
  if(!inRange.length)list.append(el('p','暂无已公布的日程','muted'))
  for(const e of inRange){
    const article=el('article',null,'record')
    const startTime=stamp(e.start_at)
    const endTime=e.end_at && e.end_at!==e.start_at?' 至 '+e.endTime:''
    article.append(el('span',names[e.event_type],'marker '+e.event_type),
      el('h3',e.title==='报名'?e.batch_title:e.title),
      el('p',startTime+endTime),link('查看来源 ↗',e.source_url))
    list.append(article)
  }
  const months=[...new Set(entries.flatMap(e=>[e.start,e.end].filter(Boolean).map(d=>d.slice(0,7))))].sort()
  if(months.length){
    const options=el('select')
    options.setAttribute('aria-label','跳转至有日程的月份')
    options.add(new Option('跳转至有日程的月份',''))
    for(const value of months) options.add(new Option(value,value))
    options.onchange=()=>{if(options.value)go(options.value)}
    list.append(options)
  }
}
function go(value){month=value;selected='';draw()}
function shift(step) {
  const [y,m]=month.split('-').map(Number)
  const date=new Date(y,m-1+step,1)
  go(dateOf(date.getFullYear(),date.getMonth()+1,1).slice(0,7))
}
export async function loadCalendar(){
  const n=++sequence
  const params=new URLSearchParams()
  if($('calendar-category').value)params.set('category',$('calendar-category').value)
  if($('calendar-favorites').checked)params.set('favorites_only','true')
  const data=await request('events/calendar?'+params)
  if(n!==sequence)return
  entries=data.map(e=>{
    // 截止于次日零点的时间段，按公告惯例在前一天标注 24:00。
    let endTime=e.end_at?stamp(e.end_at):''
    if(endTime.endsWith(' 00:00') && e.start_at!==e.end_at){
      endTime=stamp(Date.parse(e.end_at)-60000).slice(0,10)+' 24:00'
    }
    return {...e,start:stamp(e.start_at).slice(0,10),end:endTime.slice(0,10),endTime}
  })
  if(!month){
    const day=today()
    const current=entries.find(e=>(e.end||e.start)>=day)
    month=(current ? (current.start<day?day:current.start) : entries.at(-1)?.start||day).slice(0,7)
  }
  draw()
}
$('prev-month').onclick=()=>shift(-1)
$('next-month').onclick=()=>shift(1)
$('month').onchange=e=>e.target.value?go(e.target.value):draw()
$('today').onclick=()=>{month=today().slice(0,7);selected=today();draw()}
for(const id of ['calendar-category','calendar-favorites'])$(id).onchange=()=>{month=selected='';loadCalendar().catch(error)}
