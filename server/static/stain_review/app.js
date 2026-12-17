'use strict';
const D=JSON.parse(document.getElementById('reviewDataset').textContent), C=ReviewCore;
const $=id=>document.getElementById(id), QA=new URLSearchParams(location.search).get('qa')==='1';
const KEY='stainquant-manual-v1:'+D.signature+(QA?':qa':':human');
const uid=()=>typeof crypto.randomUUID==='function'?crypto.randomUUID():'r-'+Date.now()+'-'+Math.random().toString(16).slice(2);
let state={profiles:[],active:''}, current=D.cards[0]?.review_id||'', storageBlocked=false;
const active=()=>state.profiles.find(p=>p.draft_id===state.active);
const now=()=>new Date().toISOString();
function message(s,bad=false){$('message').textContent=s;$('message').classList.toggle('error',bad);}
function audit(p,action,target,before='',after=''){p.events.push({at:now(),action,target,before:String(before).slice(0,5000),after:String(after).slice(0,5000)});p.updated_at=now();}
function persist(){
  if(storageBlocked){$('saveStatus').textContent='僅在記憶體，請下載JSON';return;}
  try{localStorage.setItem(KEY,JSON.stringify(state));$('saveStatus').textContent='已暫存於本機瀏覽器';}
  catch{$('saveStatus').textContent='無法暫存，請下載JSON';message('瀏覽器無法暫存。資料仍在本頁，請先下載JSON備份。',true);}
}
try{
 const raw=localStorage.getItem(KEY);
 if(raw){const x=JSON.parse(raw);if(!Array.isArray(x.profiles)||x.profiles.length>200)throw Error();
  state={active:x.active,profiles:x.profiles.map(p=>({...C.parseBackup(JSON.stringify(C.pack(p,D,QA)),D,QA),draft_id:String(p.draft_id),label:p.label||'',created_at:p.created_at,updated_at:p.updated_at}))};}
}catch{storageBlocked=true;message('先前暫存無法讀取，原資料未覆寫。請匯入備份或下載目前進度。',true);}
$('qaNotice').hidden=!QA;
function profileDialog(){
 $('profiles').replaceChildren();
 for(const p of state.profiles){const b=document.createElement('button');b.className='profile-choice';b.textContent=p.name+(p.label?' · '+p.label:'')+' · '+Object.values(p.records).filter(C.complete).length+'/'+D.cards.length;b.onclick=()=>{state.active=p.draft_id;persist();$('profileDialog').close();render();};$('profiles').append(b);}
 $('closeProfiles').hidden=!active();$('profileDialog').showModal();
}
$('switchReviewer').onclick=profileDialog;
$('closeProfiles').onclick=()=>{if(active())$('profileDialog').close();};
$('profileDialog').addEventListener('cancel',e=>{if(!active())e.preventDefault();});
$('createProfile').onclick=()=>{
 const name=$('newName').value.trim();if(!name){$('profileMessage').textContent='請填寫姓名或代號。';return;}
 if(state.profiles.some(p=>p.name.toLocaleLowerCase()===name.toLocaleLowerCase())){$('profileMessage').textContent='已有同名核對紀錄，請選擇上方草稿。';return;}
 const records=Object.fromEntries(D.cards.map(c=>[c.review_id,C.blank(c.review_id)]));
 const p={draft_id:uid(),reviewer_id:uid(),name,records,annotations:[],events:[],scan_reviewed_at:'',created_at:now(),updated_at:now()};
 audit(p,'create_review',D.id);state.profiles.push(p);state.active=p.draft_id;persist();$('newName').value='';$('profileMessage').textContent='';$('profileDialog').close();render();message('已建立你的核對草稿。');
};
function ids(){const p=active();return D.cards.filter(c=>{const r=p?.records[c.review_id];if(!r)return true;switch($('filter').value){case'pending':return!C.complete(r);case'done':return C.complete(r);case'uncertain':return r.marker_A_call==='UNKNOWN'||r.marker_B_call==='UNKNOWN'||r.segmentation_usable==='uncertain';default:return true;}}).map(c=>c.review_id);}
function renderProgress(){
 const p=active(),n=p?Object.values(p.records).filter(C.complete).length:0;
 $('progressText').textContent=`${n} / ${D.cards.length} 已核對`;$('progressPercent').textContent=Math.round((D.cards.length?n/D.cards.length:0)*100)+'%';$('progress').value=n;
 $('caseGrid').replaceChildren();
 for(const id of ids()){const r=p?.records[id],b=document.createElement('button');b.textContent=id;b.setAttribute('aria-label',id+(C.complete(r||{})?' 已核對':' 尚未完成'));b.className=(id===current?'selected ':'')+(C.complete(r||{})?'done':'');b.onclick=()=>{current=id;render();};$('caseGrid').append(b);}
 if(!ids().length){const p=document.createElement('p');p.textContent='沒有符合的圖卡。';$('caseGrid').append(p);}
}
function render(){
 const p=active(),card=D.cards.find(c=>c.review_id===current),r=p?.records[current]||C.blank(current);
 $('reviewerLabel').textContent=p?p.name:'尚未選擇核對者';$('caseTitle').textContent=current;if(card){protectedImage($('cardImage'),card.image);protectedImage($('zoomImage'),card.image);}
 $('recordStatus').textContent=C.complete(r)?'已核對':C.ready(r)?'待儲存確認':'尚未核對';$('recordStatus').classList.toggle('saved',C.complete(r));
 for(const name of ['marker_A_call','marker_B_call','segmentation_usable'])document.querySelectorAll(`input[name="${name}"]`).forEach(el=>el.checked=el.value===r[name]);
 $('reason').value=r.reason;renderProgress();renderAnnotations();
}
function changed(field,value){const p=active();if(!p)return;const r=p.records[current];if(r[field]===value)return;audit(p,'edit_'+field,current,r[field],value);r[field]=value;r.updated_at=now();r.reviewed_at='';persist();renderProgress();$('recordStatus').textContent='待儲存確認';$('recordStatus').classList.remove('saved');}
document.querySelectorAll('#reviewForm input[type=radio]').forEach(el=>el.onchange=()=>changed(el.name,el.value));
$('reason').oninput=()=>changed('reason',$('reason').value);
function saveReview(goNext=false){
 const p=active();if(!p)return;const r=p.records[current];if(!C.ready(r)){message('請選擇兩個標記的判讀與核的圈選情況；看不清楚可以選「不確定／無法判斷」。',true);return;}
 const t=now();audit(p,'commit_review',current,r.reviewed_at,t);r.reviewed_at=t;r.updated_at=t;persist();
 if(goNext){const at=D.cards.findIndex(c=>c.review_id===current);const following=[...D.cards.slice(at+1),...D.cards.slice(0,at+1)];current=(following.find(c=>!C.complete(p.records[c.review_id]))||D.cards[(at+1)%D.cards.length]).review_id;}
 render();message('核對已儲存。');
}
$('saveReview').onclick=()=>saveReview();$('saveNext').onclick=()=>saveReview(true);$('reviewForm').onsubmit=e=>{e.preventDefault();saveReview(true);};
function move(step){const visible=ids();if(!visible.length)return;let i=visible.indexOf(current);if(i<0)i=0;else i=(i+step+visible.length)%visible.length;current=visible[i];render();}
$('previous').onclick=()=>move(-1);$('next').onclick=()=>move(1);$('filter').onchange=()=>{const v=ids();if(v.length&&!v.includes(current))current=v[0];render();};
$('zoom').onchange=()=>{$('cardImage').style.width=$('zoom').value+'%';};
$('fullscreen').onclick=()=>$('zoomDialog').showModal();$('closeZoom').onclick=()=>$('zoomDialog').close();
$('cardImage').onerror=()=>message('圖卡無法載入。請確認cards資料夾與網頁放在一起。',true);
function download(name,text,type){const url=URL.createObjectURL(new Blob([text],{type}));const a=document.createElement('a');a.href=url;a.download=name;a.click();setTimeout(()=>URL.revokeObjectURL(url),2000);}
function safeName(){return(active()?.name||'review').replace(/[^\p{L}\p{N}_-]/gu,'_').slice(0,60);}
$('exportJSON').onclick=()=>{const p=active();if(!p)return;download(`stain-review-${safeName()}${QA?'-TEST':''}.json`,JSON.stringify(C.pack(p,D,QA),null,2),'application/json');message('JSON備份已下載，包含草稿、已核對項目及圈選修正。');};
$('exportCSV').onclick=()=>{const p=active();if(!p)return;const rows=C.csvRecords(p,D,QA);download(`stain-review-${safeName()}${QA?'-TEST':''}.csv`,C.csv(rows,['review_id','marker_A_call','marker_B_call','segmentation_usable','reason','reviewer','review_date','reviewer_id','reviewer_type','dataset_id','image_sha256','record_status']),'text/csv;charset=utf-8');message('CSV已匯出；record_status=draft的列仍屬未完成。');};
$('importButton').onclick=()=>$('importFile').click();
$('importFile').onchange=async()=>{
 const file=$('importFile').files[0];if(!file)return;
 try{const p=C.parseBackup(await file.text(),D,QA);p.draft_id=uid();p.label='匯入副本';p.created_at=now();p.updated_at=now();audit(p,'import_backup',D.id,'',file.name);state.profiles.push(p);state.active=p.draft_id;persist();if($('profileDialog').open)$('profileDialog').close();render();message('備份已匯入為另一份草稿，原進度未覆寫；核對者身份保持不變。');}
 catch(e){message('匯入失敗：'+e.message,true);}finally{$('importFile').value='';}
};
function setMode(scan){$('cardMode').hidden=scan;$('scanMode').hidden=!scan;$('cardTab').classList.toggle('active',!scan);$('scanTab').classList.toggle('active',scan);$('cardTab').setAttribute('aria-pressed',String(!scan));$('scanTab').setAttribute('aria-pressed',String(scan));}
$('cardTab').onclick=()=>setMode(false);$('scanTab').onclick=()=>setMode(true);
const NS='http://www.w3.org/2000/svg';
for(const c of D.candidates){const path=document.createElementNS(NS,'path');path.setAttribute('d',c.path);path.dataset.id=c.id;const title=document.createElementNS(NS,'title');title.textContent='原候選 '+c.id;path.append(title);$('contours').append(path);}
$('scanChannel').onchange=()=>{protectedImage($('scanImage'),$('scanChannel').value==='dna'?'roi_dna.png':'roi_composite.png');};
$('showContours').onchange=()=>{$('contours').style.display=$('showContours').checked?'':'none';};
$('scanZoom').onchange=()=>{$('scanStage').style.width=Number($('scanZoom').value)*100+'%';};
function addAnnotation(type,x,y,candidate_id=null){
 const p=active();if(!p)return;
 if(type==='flag_false_positive'&&p.annotations.some(a=>a.type===type&&a.candidate_id===candidate_id)){message('這個候選已有誤圈標記。');return;}
 const a={id:uid(),type,x,y,candidate_id,note:$('pointNote').value.trim(),created_at:now()};p.annotations.push(a);p.scan_reviewed_at='';audit(p,'add_annotation',a.id,'',JSON.stringify(a));persist();renderAnnotations();message(type==='missed_point'?'已新增漏圈候選位置。':'已標記有疑慮的原圈選；原候選仍保留。');
}
$('scanOverlay').addEventListener('click',e=>{
 const rect=$('scanOverlay').getBoundingClientRect(),x=Math.max(0,Math.min(D.width-.001,(e.clientX-rect.left)/rect.width*D.width)),y=Math.max(0,Math.min(D.height-.001,(e.clientY-rect.top)/rect.height*D.height));
 const target=e.target.closest('path[data-id]'),type=document.querySelector('input[name=scanTool]:checked').value;
 if(type==='flag_false_positive'){if(!target){message('請點選原始圈選輪廓內部。',true);return;}const id=Number(target.dataset.id),c=D.candidates.find(c=>c.id===id);addAnnotation(type,c.x,c.y,id);}
 else{addAnnotation(type,Math.round(x*10)/10,Math.round(y*10)/10);if(target)message('已新增位置，但它也位於原圈選內；請確認是否為合併核或重複標記。');}
});
function renderAnnotations(){
 const p=active(),annotations=p?.annotations||[];const misses=annotations.filter(a=>a.type==='missed_point').length;
 $('annotationCount').textContent=`漏圈 ${misses} · 誤圈 ${annotations.length-misses}`;$('annotationList').replaceChildren();$('marks').replaceChildren();
 document.querySelectorAll('#contours path').forEach(el=>el.classList.toggle('flagged',annotations.some(a=>a.type==='flag_false_positive'&&a.candidate_id===Number(el.dataset.id))));
 for(const a of annotations){
  const circle=document.createElementNS(NS,'circle');circle.setAttribute('cx',a.x);circle.setAttribute('cy',a.y);circle.setAttribute('r',a.type==='missed_point'?4:6);circle.classList.add(a.type);$('marks').append(circle);
  const row=document.createElement('div');row.className='annotation';const span=document.createElement('span');span.textContent=(a.type==='missed_point'?'漏圈':'誤圈 #'+a.candidate_id)+` (${a.x.toFixed(1)}, ${a.y.toFixed(1)})`+(a.note?' · '+a.note:'');const undo=document.createElement('button');undo.textContent='撤回';undo.setAttribute('aria-label','撤回標記 '+a.id);undo.onclick=()=>{audit(p,'retract_annotation',a.id,JSON.stringify(a),'');p.annotations=p.annotations.filter(v=>v.id!==a.id);p.scan_reviewed_at='';persist();renderAnnotations();};row.append(span,undo);$('annotationList').append(row);
 }
 $('scanReviewed').checked=!!p?.scan_reviewed_at;
}
$('scanReviewed').onchange=()=>{const p=active();if(!p)return;const before=p.scan_reviewed_at;p.scan_reviewed_at=$('scanReviewed').checked?now():'';audit(p,'confirm_scan',D.id,before,p.scan_reviewed_at);persist();};
$('exportAnnotations').onclick=()=>{const p=active();if(!p)return;const rows=p.annotations.map(a=>({...a,reviewer:p.name,reviewer_id:p.reviewer_id,reviewer_type:QA?'test':'human_self_review',dataset_id:D.id,scan_reviewed_at:p.scan_reviewed_at}));download(`stain-corrections-${safeName()}${QA?'-TEST':''}.csv`,C.csv(rows,['id','type','candidate_id','x','y','note','created_at','reviewer','reviewer_id','reviewer_type','dataset_id','scan_reviewed_at']),'text/csv;charset=utf-8');message('圈選修正已匯出；補點不等同實例遮罩真值。');};

const protectedImages=new Map();
async function protectedImage(el,path){
 el.dataset.expected=path;
 try{if(!protectedImages.has(path))protectedImages.set(path,(async()=>{const r=await fetch(D.ep_api_base+'/review/'+path,{headers:{Authorization:'Bearer '+(sessionStorage.getItem('ep_stain_token')||'')}});if(!r.ok)throw Error('影像讀取失敗，請回EP重新登入。');return URL.createObjectURL(await r.blob());})());const url=await protectedImages.get(path);if(el.dataset.expected===path)el.src=url;}catch(e){message(e.message,true);}
}
$('saveEP').onclick=async()=>{const p=active();if(!p)return;const b=$('saveEP');b.disabled=true;try{const r=await fetch(D.ep_api_base+'/reviews',{method:'POST',headers:{'Content-Type':'application/json',Authorization:'Bearer '+(sessionStorage.getItem('ep_stain_token')||'')},body:JSON.stringify({review:C.pack(p,D,QA)})});const x=await r.json();if(!r.ok)throw Error(x.detail||'保存失敗');message(QA?'已保存EP介面測試版本；不計入人工真值。':'已另存EP核對版本 '+x.review_id+'，原始模型結果保持。');}catch(e){message(e.message,true);}finally{b.disabled=false;}};

protectedImage($('scanImage'),'roi_dna.png');if(!D.cards.length){$('cardTab').hidden=true;setMode(true);}render();if(!active())profileDialog();else persist();
