import {$, button, categories, el, error, icon, link, notify, request, showDialog, stamp, statuses} from './ui.js'
import {loadCalendar} from './calendar.js'

const form=$('filters')
let view, page=1, status='', summary, regions=[], lastQuery='', currentRequest=0, regionRequest=0
let searchTimer
const place = job => job.locations.filter(l=>l.location_type==='WORK_LOCATION').map(l=>l.raw_text).join('、') || '未注明'
function guide() {
  const nodes=[el('p','在项目根目录打开 PowerShell，依次执行以下命令。请把文件路径替换为你下载的官方文件。')]
  for (const [label,cmd] of [
    ['1. 初始化数据库并采集国考公告','init-db'],
    ['公告会创建批次，岗位需另外导入。','run-source national_civil_service --max-items 1'],
    ['2. 手工下载同年度招考简章并试跑','import-national-exam "D:\\下载\\2027年度招考简章.xls" --dry-run'],
    ['3. 核对年度、岗位数和招录人数，确认后写入','import-national-exam "D:\\下载\\2027年度招考简章.xls"'],
    ['也可以单独导入江西科晨单页招聘需求 PDF','import-state-grid-pdf "D:\\下载\\招聘需求.pdf"']
  ]) nodes.push(el('h3',label),el('pre','.\\.venv\\Scripts\\python.exe -m app.cli '+cmd))
  nodes.push(el('p','导入后点击右上角「刷新数据」。文件没有年度时，按提示加上 --batch-source-id 指定对应批次。','muted'))
  showDialog('导入岗位',...nodes)
}
function populate(select,options) {
  const prev=select.value
  select.replaceChildren(select.options[0],...options)
  if(options.some(o=>o.value===prev)) select.value=prev
}
function cities(reset=false) {
  const province=regions.find(p=>p.name===$('province').value)
  populate($('city'),(province?.cities || []).map(c=>new Option(c.name,c.name)))
  $('city').disabled=!province?.cities.length
  if(reset) $('city').value=''
}
async function locations() {
  const n=++regionRequest
  const cat=$('category').value
  const list=await request('location-options'+(cat?'?categories='+cat:''))
  if(n!==regionRequest) return
  regions=list
  populate($('province'),list.map(p=>new Option(p.name,p.name)))
  cities()
}
async function inventory() {
  summary=await request('positions/summary')
  $('favorite-count').textContent=summary.favorites
  $('inventory').textContent='已收录 '+summary.total.toLocaleString()+' 个岗位'
  populate($('year'),summary.years.map(y=>new Option(y+' 年',String(y))))
}
function savedButton(job) {
  const b=button('',async()=>{
    b.disabled=true
    try {
      const data=await request('positions/'+job.id+'/favorite',{
        method:'PUT',headers:{'Content-Type':'application/json'},body:JSON.stringify({is_favorite:!job.is_favorite})
      })
      job.is_favorite=data.is_favorite
      render()
      notify(job.is_favorite?'已加入我的收藏':'已取消收藏')
      await inventory()
      await search()
    } catch(e) {notify(e.message)}
    finally {b.disabled=false}
  },'save')
  function render(){
    b.setAttribute('aria-pressed',String(job.is_favorite))
    b.replaceChildren(icon('star'),job.is_favorite?'已收藏':'收藏')
  }
  render()
  return b
}
async function details(id) {
  try {
    const j=await request('positions/'+id)
    const actions=el('div',null,'row')
    actions.append(savedButton(j),link('查看官方公告 ↗',j.announcement_url || j.source_url))
    const content=[el('p',j.batch_title,'muted'),actions]
    for(const [heading,fields] of [
      ['岗位信息',{'招录单位':j.employer_name||j.organization_name,'用人司局':j.department,'职位代码':j.position_code,'招录人数':j.headcount,
        '工作地点':place(j),'落户地点':j.settlement_location,'职位简介':j.description,'机构性质':j.institution_nature,'机构层级':j.institution_level,'职位属性':j.position_attribute,'职位分布':j.position_distribution}],
      ['报考要求',{'学历':j.education,'学位':j.degree,'专业':j.majors_raw,'政治面貌':j.political_status,'基层工作年限':j.work_experience,'基层项目经历':j.service_project_experience,
        '招录对象':({GRADUATE:'毕业生',FRESH_GRADUATE:'应届生',SOCIAL:'社会人员',PUBLIC:'公开招录'})[j.audience_type],
        '毕业年度':j.graduate_year,'年龄要求':j.age_requirement,'户籍要求':j.household_requirement,'其他要求':j.other_requirements}],
      ['考试与联系',{'报名状态':statuses[j.status],'报名开始':stamp(j.application_start_at),'报名截止':stamp(j.application_end_at),'考试类别':j.exam_category,'专业能力测试':j.professional_test_required,'面试比例':j.interview_ratio,'咨询电话':j.contact_phone,'部门网站':j.department_website}]
    ]){
      const dl=el('dl')
      for(const [name,value] of Object.entries(fields)){
        const dd=el('dd',value??'未注明')
        if(name==='部门网站' && /^https?:\/\//i.test(value)) dd.replaceChildren(link(value,value))
        dl.append(el('dt',name),dd)
      }
      content.push(el('h3',heading),dl)
    }
    showDialog(j.title,...content)
  } catch(e){error(e)}
}
function card(job) {
  const article=el('article',null,'panel job')
  const top=el('div',null,'bar')
  const heading=el('div',null,'row')
  const badge=el('span',statuses[job.status], 'badge '+job.status)
  heading.append(button(job.title,()=>details(job.id),'job-title'),badge)
  top.append(heading,savedButton(job))
  const agency=[job.employer_name || job.organization_name,job.department].filter(Boolean).join(' · ')
  const meta=el('div',null,'row meta')
  for (const value of [place(job),job.education,job.political_status,job.headcount==null?null:'招 '+job.headcount+' 人']) {
    if(value) meta.append(el('span',value))
  }
  meta.firstChild.prepend(icon('pin'))
  const bottom=el('div',null,'bar bottom')
  const deadline=job.application_end_at?'报名截止 '+stamp(job.application_end_at):'截止时间未公布'
  const more=button('岗位详情',()=>details(job.id),'plain')
  more.append(icon('right'))
  bottom.append(el('span',[job.year,categories[job.recruitment_type],job.position_code,deadline].filter(Boolean).join('  ·  ')),more)
  article.append(top,el('p',agency,'agency'),meta,el('p','专业要求　'+(job.majors_raw||'未注明'),'major'),bottom)
  return article
}
function empty() {
  const box=el('div',null,'panel empty')
  const favorite=view==='favorites' && summary?.favorites===0
  const fresh=summary?.total===0 && !favorite
  box.append(icon(favorite?'star':fresh?'case':'search'),
    el('h2',favorite?'还没有收藏岗位':fresh?'还没有导入岗位':'没有找到符合条件的岗位'),
    el('p',favorite?'在岗位列表或详情中点亮星标，就能在这里快速找到。':fresh?'先采集招聘公告，再导入官方职位表，即可按条件查找岗位。':'可以减少筛选条件，或尝试其他专业和地区。','muted'),
    button(favorite?'去查岗位':fresh?'查看导入步骤':'清空条件',favorite?()=>location.hash='positions':fresh?guide:()=>form.reset(),'primary'))
  return box
}
function query(){
  const params=new URLSearchParams()
  for(const [key,v] of new FormData(form)) if(v.trim())params.set(key,v.trim())
  if(status) params.set('statuses',status)
  if(view==='favorites') params.set('favorites_only','true')
  return params
}
async function search(reset=false) {
  clearTimeout(searchTimer)
  if(!['positions','favorites'].includes(view)) return
  if(reset) page=1
  const n=++currentRequest
  const params=query()
  const size=Number($('page-size').value)
  $('export').disabled=true
  $('total').textContent='查询中…'
  try{
    const data=await request('positions?'+params+'&page='+page+'&page_size='+size)
    if(n!==currentRequest) return
    const pages=Math.max(1,Math.ceil(data.total/size))
    if(page>pages){page=pages;return search()}
    error()
    lastQuery=params.toString()
    $('results').replaceChildren(...(data.items.length?data.items.map(card):[empty()]))
    $('total').textContent='共 '+data.total.toLocaleString()+' 个岗位'
    $('export').disabled=!data.total
    $('pager').hidden=pages<=1
    $('previous').disabled=page===1
    $('next').disabled=page===pages
    $('pages').textContent=page+' / '+pages
  } catch(e){
    if(n===currentRequest){error(e);$('total').textContent='查询失败';$('results').replaceChildren();$('pager').hidden=true}
  }
}
function setStatus(value){
  status=value
  let buttonMatched=false
  for(const tab of document.querySelectorAll('[data-status]')){
    tab.setAttribute('aria-pressed',tab.dataset.status===status)
    buttonMatched ||= tab.dataset.status===status
  }
  $('other-status').value=buttonMatched?'':status
  $('other-status').classList.toggle('selected',!buttonMatched)
}
async function system(){
  const [sources,runs]=await Promise.all([request('sources/coverage'),request('crawl-runs')])
  $('sources').replaceChildren(...sources.map(s=>{
    const box=el('div',null,'record'), head=el('div',null,'bar')
    const text=({HEALTHY:'运行正常',UNKNOWN:'待验证',DEGRADED:'需要检查',PAUSED:'已暂停'})[s.health_status]
    head.append(el('strong',s.name),el('span',s.enabled?text:'未启用','badge '+(s.enabled?s.health_status:'')))
    box.append(head,el('p',s.access_note||s.key),el('small','最近成功　'+(s.last_success_at?stamp(s.last_success_at):'暂无记录')))
    return box
  }))
  $('runs').replaceChildren(...runs.map(r=>{
    const box=el('div',null,'record')
    const text=({SUCCEEDED:'成功',FAILED:'失败',SKIPPED:'已跳过',RUNNING:'采集中'})[r.status]
    const source=sources.find(s=>s.id===r.source_id)
    box.append(el('strong',stamp(r.started_at)+'　'+(source?.name||'来源 '+r.source_id)+' · '+text),
      el('p','获取 '+r.fetched_count+'　解析 '+r.parsed_count+'　新增 '+r.new_count+'　更新 '+r.changed_count))
    if(r.error_message) box.append(el('p',r.error_message,'error'))
    return box
  }))
  if(!runs.length) $('runs').append(el('p','暂无采集记录','muted'))
}
async function refresh() {
  error()
  $('refresh').disabled=true
  try{
    await inventory()
    $('connection').textContent='数据库已连接'
    $('updated').textContent='上次读取 '+stamp(Date.now()).slice(11)
    if(view==='system') await system()
    else if(view==='calendar') await loadCalendar()
    else {await locations(); await search()}
  } catch(e){$('connection').textContent='读取异常';error(e)}
  finally{$('refresh').disabled=false}
}
function navigate(){
  const links=[...document.querySelectorAll('nav a')]
  const current=links.find(l=>l.hash===location.hash)||links[0]
  view=current.hash.slice(1)
  for(const a of links) a===current?a.setAttribute('aria-current','page'):a.removeAttribute('aria-current')
  $('title').textContent=current.dataset.title
  document.title=$('title').textContent+' · 岗位雷达'
  $('calendar').hidden=view!=='calendar'
  $('system').hidden=view!=='system'
  $('jobs').hidden=$('job-actions').hidden=['calendar','system'].includes(view)
  $('dialog').close()
  currentRequest++
  page=1
  window.scrollTo(0,0)
  refresh()
}
for(const node of document.querySelectorAll('nav a')) node.dataset.title=node.textContent.replace(/\d+$/, '').trim()
for(const node of document.querySelectorAll('[data-icon]')) node.replaceWith(icon(node.dataset.icon))
for(const [key,text] of Object.entries(categories)){
  for(const id of ['category','calendar-category']) $(id).add(new Option(text,key))
}
for(const [key,text] of Object.entries(statuses).slice(3)) $('other-status').add(new Option(text,key))
$('refresh').onclick=refresh
$('guide').onclick=guide
$('close').onclick=()=>$('dialog').close()
$('export').onclick=()=>{location.href='/api/positions/export?'+lastQuery}
$('page-size').onchange=()=>search(true)
$('other-status').onchange=e=>{setStatus(e.target.value);search(true)}
for(const tab of document.querySelectorAll('[data-status]')) tab.onclick=()=>{setStatus(tab.dataset.status);search(true)}
form.onsubmit=e=>{e.preventDefault();search(true)}
form.oninput=e=>{
  if(e.target.tagName==='INPUT' && e.target.type!=='checkbox'){
    clearTimeout(searchTimer)
    currentRequest++
    $('export').disabled=true
    searchTimer=setTimeout(()=>search(true),350)
  }
}
form.onchange=async e=>{
  if(e.target.tagName==='INPUT' && e.target.type!=='checkbox') return
  if(e.target.id==='category'){
    $('export').disabled=true
    currentRequest++
    $('province').value=''
    cities(true)
    try{await locations()}catch(e){error(e);return}
  }
  if(e.target.id==='province')cities(true)
  search(true)
}
form.onreset=()=>{
  setStatus('')
  setTimeout(()=>{cities(true);locations().then(()=>search(true)).catch(error)},0)
}
for(const [id,step] of [['previous',-1],['next',1]]) $(id).onclick=()=>{page+=step;search();$('status-tabs').scrollIntoView()}
window.addEventListener('hashchange',navigate)
window.addEventListener('pageshow',e=>{if(e.persisted) refresh()})
navigate()
