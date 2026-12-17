import {$, button, categories, el, error, notify, request, showDialog, stamp} from './ui.js'

const json=(method,data)=>({method,headers:{'Content-Type':'application/json'},body:JSON.stringify(data)})
const kinds={new:'新收录',start:'即将报名',end:'即将截止'}
const audience={graduate:'应届毕业生',social:'社会人员',experience:'要求基层经历',no_experience:'基层年限不限'}
let saved, dirty=false, page=1, version=0, openJob
const profile=$('profile-form')

export function canMatch(){
  return !!saved && !dirty
}
function state(){
  $('profile-info').textContent=dirty?'档案有修改，请保存后重新匹配':saved?'正在使用已保存的档案':'请先填写并保存档案'
  $('clear-profile').hidden=!saved
}
export async function loadProfile(){
  const data=await request('profile')
  if(dirty)return
  saved=data
  for(const field of profile.elements) if(field.name)field.value=data?.[field.name]??''
  state()
}
function description(filters,mode){
  return [mode==='strict'?'档案严格匹配':mode==='smart'?'按最新档案匹配':'',
    filters.favorites_only?'仅收藏':'',filters.year,filters.categories?.map(c=>categories[c]).join('、'),
    filters.province_name,filters.city_name,filters.include_broader_scope?'含统筹和地点待定':'',
    filters.keyword,filters.education,filters.major,filters.political_status,audience[filters.audience]
  ].filter(Boolean).join(' · ')||'全部在报和即将报名岗位'
}

export function subscribe(params,smart){
  if(smart && !canMatch())return notify('请先保存档案')
  const mode=smart?$('strict').checked?'strict':'smart':'all'
  const filters=Object.fromEntries(params)
  delete filters.statuses
  if(filters.categories) filters.categories=[filters.categories]
  if(filters.year) filters.year=Number(filters.year)
  for(const k of ['favorites_only','include_broader_scope']) filters[k]=filters[k]==='true'
  const form=$('rule-template').content.firstElementChild.cloneNode(true)
  const label=description(filters,mode)
  form.querySelector('#rule-summary').textContent=label
  form.elements.namedItem('name').value=label.slice(0,50)
  form.onsubmit=async e=>{
    e.preventDefault()
    const data=new FormData(form)
    const payload={name:data.get('name').trim(),kinds:data.getAll('kinds'),hours:Number(data.get('hours')),filters,mode}
    const message=form.querySelector('.error')
    const submit=form.querySelector('button')
    try{
      if(!payload.name || !payload.kinds.length)throw new Error('请填写名称并选择至少一种提醒')
      submit.disabled=true
      await request('subscriptions',json('POST',payload))
      $('dialog').close()
      location.hash='alerts'
      notify('订阅已保存')
    }catch(e){message.hidden=false;message.textContent=e.message}
    finally{submit.disabled=false}
  }
  showDialog('订阅当前条件',form)
}

async function modify(path,method,data){
  try{
    await request(path,json(method,data))
    await loadAlerts()
  }catch(e){error(e)}
}
function ruleRow(rule,hasProfile){
  const item=el('div',null,'record')
  const bar=el('div',null,'bar')
  const controls=el('div',null,'row')
  const path='subscriptions/'+rule.id
  controls.append(button(rule.enabled?'暂停':'恢复',()=>modify(path,'PUT',{enabled:!rule.enabled})),
    button('删除',()=>{if(confirm('删除「'+rule.name+'」和对应提醒？'))modify(path,'DELETE')},'plain'))
  const status=!rule.enabled?'已暂停':rule.mode!=='all'&&!hasProfile?'等待填写档案':'跟踪中'
  bar.append(el('strong',rule.name+' · '+status),controls)
  item.append(bar,el('p',description(rule.filters,rule.mode)),el('small',
    rule.kinds.map(k=>kinds[k]).join('、')+(rule.kinds.some(k=>k!=='new')?' · 提前 '+rule.hours+' 小时':'')))
  return item
}
function messageRow(a){
  const item=el('div',null,'record')
  const bar=el('div',null,'bar')
  const mark=()=>modify('alerts/read','PUT',{id:a.id})
  bar.append(button(a.title,()=>{openJob(a.position_id);if(!a.is_read)mark()},'job-title'))
  bar.append(a.is_read?el('small','已读'):button('标为已读',mark,'plain'))
  item.append(bar,el('p',a.employer),el('small',[kinds[a.kind],stamp(a.event_at),a.subscription].join(' · ')))
  return item
}
function desktopEnabled(){
  return 'Notification' in window && Notification.permission==='granted' && localStorage.getItem('desktop')==='on'
}
function announce(data){
  $('alert-count').textContent=data.unread
  const top=data.items[0]
  if(!data.unread||!top||top.is_read)return
  const key='alert-last'
  if(top.id<=Number(localStorage.getItem(key)))return
  localStorage.setItem(key,top.id)
  const message='有 '+data.unread+' 条未读岗位提醒'
  if(location.hash!=='#alerts')notify(message)
  if(desktopEnabled()){
    try{
      const n=new Notification(message,{body:kinds[top.kind]+' · '+top.title,tag:'examdesk'})
      n.onclick=()=>{window.focus();location.hash='alerts';n.close()}
    }catch{notify('浏览器不支持桌面通知，请查看订阅提醒')}
  }
}
export async function loadAlerts(check=false){
  const n=++version
  if(check)await request('alerts/check',{method:'POST'})
  const first=await request('alerts')
  if(version!==n)return
  announce(first)
  if(location.hash!=='#alerts')return
  const [rules,data,profile]=await Promise.all([
    request('subscriptions'),
    page===1&&!$('unread-only').checked?first:request('alerts?page='+page+'&unread_only='+$('unread-only').checked),
    request('profile')
  ])
  if(version!==n || location.hash!=='#alerts')return
  if(page>1 && !data.items.length){page=1;return loadAlerts()}
  $('rules').replaceChildren(...(rules.length?rules.map(r=>ruleRow(r,!!profile)):[el('p','还没有订阅。','muted')]))
  $('messages').replaceChildren(...(data.items.length?data.items.map(messageRow):[el('p','暂无符合条件的提醒。','muted')]))
  $('read-all').disabled=!first.unread
  $('alert-pages').hidden=page===1&&!data.more
  $('alert-page').textContent='第 '+page+' 页'
  $('alert-prev').disabled=page===1
  $('alert-next').disabled=!data.more
  $('desktop').textContent=desktopEnabled()?'关闭桌面通知':'开启桌面通知'
}
export function initPersonal(search,details){
  openJob=details
  profile.oninput=()=>{dirty=true;state();search(true)}
  profile.onsubmit=async e=>{
    e.preventDefault()
    const data=Object.fromEntries([...new FormData(profile)].map(([k,v])=>[k,v.trim()]).filter(([,v])=>v))
    if(!Object.keys(data).length)return notify('请至少填写一项报考条件')
    try{
      saved=await request('profile',json('PUT',data))
      dirty=false
      state()
      await search(true)
      await loadAlerts()
    }catch(e){error(e)}
  }
  $('clear-profile').onclick=async()=>{
    if(!confirm('清除本机报考档案？关联订阅将等待重新填写。'))return
    try{
      await request('profile',{method:'DELETE'})
      dirty=false
      await loadProfile()
      await search(true)
      await loadAlerts()
    }catch(e){error(e)}
  }
  $('strict').onchange=()=>search(true)
  $('read-all').onclick=()=>modify('alerts/read','PUT',{all:true})
  $('unread-only').onchange=()=>{page=1;loadAlerts().catch(error)}
  for(const [id,step] of [['alert-prev',-1],['alert-next',1]]) $(id).onclick=()=>{page+=step;loadAlerts().catch(error)}
  $('desktop').onclick=async()=>{
    if(!('Notification' in window))return notify('浏览器不支持桌面通知，请使用站内提醒')
    if(desktopEnabled())localStorage.removeItem('desktop')
    else if(await Notification.requestPermission()==='granted')localStorage.setItem('desktop','on')
    else return notify('未获得通知权限，仍可查看站内提醒')
    loadAlerts().catch(error)
  }
  async function poll(){
    try{await loadAlerts(true)}catch(e){if(location.hash==='#alerts')error(e)}
    finally{setTimeout(poll,60000)}
  }
  if(location.hash!=='#alerts')poll()
  else setTimeout(poll,60000)
}
