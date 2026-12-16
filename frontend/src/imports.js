import {$, categories, el, notify, request, showDialog, today} from './ui.js'

async function post(path, init) {
  const response=await fetch('/api/imports/'+path,{...init, method:'POST'})
  const result=await response.json()
  if(!response.ok) {
    throw new Error(typeof result.detail==='string'?result.detail:'请检查文件和批次信息')
  }
  return result
}

function preview(data) {
  const box=el('section',null,'preview')
  box.append(el('strong',data.title))
  const metrics=el('div',null,'metrics')
  for(const [name,count] of [
    ['岗位',data.positions],['新增',data.inserted],['更新',data.updated],['未变',data.unchanged]
  ]){
    const item=el('div',name)
    item.append(el('b',count.toLocaleString()))
    metrics.append(item)
  }
  box.append(metrics)
  const info=[data.year+' 年度', data.headcount==null?'招录总人数未明确':'共招录 '+data.headcount+' 人']
  if(data.created_batch!=null)info.push(data.created_batch?'新建批次':'已有批次')
  if(data.duplicate_rows)info.push('已去重 '+data.duplicate_rows+' 行')
  box.append(el('small',info.join(' · ')))
  if(data.samples?.length){
    const list=el('div',null,'sample-list')
    for(const item of data.samples)list.append(el('p',[item.code,item.employer,item.title,item.address].filter(Boolean).join(' · ')))
    box.append(list)
  }
  if(data.unmatched_location_count){
    box.append(el('p','有 '+data.unmatched_location_count+' 种地点未识别，仍会保留原文。请核对：'+
      data.unmatched_location_samples.join('、'),'warning'))
  }
  if(data.dry_run && data.updated)box.append(el('p','同一岗位将按新表更新，缺失的岗位字段可能变为空。请核对后再确认。','warning'))
  return box
}

export function openImport(onSaved) {
  showDialog('导入岗位',$('import-template').content.cloneNode(true))
  const form=$('import-form'), controls=form.elements
  const output=$('import-output'), submit=$('submit-import'), step=$('import-step')
  const format=controls.namedItem('format'), file=controls.namedItem('file')
  const national=controls.namedItem('batch_source_id'), sync=$('sync'), message=$('sync-result')
  const group=form.querySelector('fieldset')
  let token='', syncing=false, completed=false
  const year=controls.namedItem('year')
  year.value=today().slice(0,4)
  const category=controls.namedItem('category')
  for(const [key,name] of Object.entries(categories)){
    if(!['CIVIL_SERVICE_NATIONAL','SOE_DIRECTORY'].includes(key))category.add(new Option(name,key))
  }
  category.value='PUBLIC_INSTITUTION'

  function invalidate(){
    token=''
    output.replaceChildren()
    submit.textContent='预览岗位'
    step.textContent='预览不会写入数据库'
  }
  function changeFormat(){
    const kind=format.value
    file.value=''
    file.accept='.'+kind
    for(const [id,extension] of [['manual','xlsx'],['national','xls'],['grid-tip','pdf']]){
      const panel=$(id)
      panel.hidden=kind!==extension
      for(const input of panel.querySelectorAll('input,select'))input.disabled=panel.hidden
    }
    invalidate()
  }
  async function batches(){
    const rows=await request('batches?category=CIVIL_SERVICE_NATIONAL')
    national.replaceChildren(new Option('按文件名或表头识别年度',''))
    for(const b of rows)national.add(new Option(b.title,b.source_batch_id))
    return rows.length
  }
  sync.onclick=async()=>{
    invalidate()
    syncing=sync.disabled=submit.disabled=true
    message.textContent='正在读取国家公务员局公告…'
    try{
      await post('national-announcement',{headers:{'X-ExamDesk-Action':'sync'}})
      const count=await batches()
      message.textContent='已同步，可用批次 '+count+' 个。'
    }catch(e){message.textContent=e.message}
    finally{syncing=sync.disabled=submit.disabled=false}
  }
  form.oninput=invalidate
  form.onchange=invalidate
  format.onchange=changeFormat
  changeFormat()
  batches().then(n=>{
    if(!n && !syncing)message.textContent='还没有国考批次，请先同步。'
  }).catch(e=>{message.textContent=e.message})

  form.onsubmit=async event=>{
    event.preventDefault()
    if(completed){
      $('dialog').close()
      return
    }
    if(group.disabled || syncing)return
    const input=file.files[0]
    if(!input || !input.name.toLowerCase().endsWith('.'+format.value) || !input.size || input.size>32*1024*1024){
      output.replaceChildren(el('p','请检查文件类型和大小，文件须非空且不超过 32 MB。','error'))
      output.scrollIntoView({block:'start'})
      return
    }
    const options={}
    for(const [k,v] of new FormData(form)){
      if(k!=='file' && k!=='format' && v) options[k]=v
    }
    const data=new FormData()
    data.set('file',input)
    data.set('options',JSON.stringify(options))
    const confirming=!!token
    if(confirming)data.set('token',token)
    group.disabled=submit.disabled=true
    submit.textContent=confirming?'正在导入…':'正在解析…'
    try{
      const result=await post(confirming?'confirm':'preview',{body:data})
      if(!form.isConnected){
        if(confirming)await onSaved()
        return
      }
      output.replaceChildren(preview(result))
      if(confirming){
        completed=true
        group.hidden=true
        step.textContent='已写入本机岗位库'
        submit.textContent='查看岗位'
        $('dialog-title').textContent='导入完成'
        notify('已导入 '+result.positions+' 个岗位')
        await onSaved()
      }else{
        token=result.token
        step.textContent='核对批次和数量后再写入'
        submit.textContent='确认导入'
      }
    }catch(e){
      invalidate()
      output.append(el('p',e.message,'error'))
    }finally{
      submit.disabled=group.disabled=false
      if(form.isConnected && $('dialog').open)output.scrollIntoView({block:'start'})
    }
  }
}
