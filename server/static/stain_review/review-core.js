(function (root) {
  'use strict';
  const CALLS = ['', 'positive', 'negative', 'UNKNOWN'];
  const SEG = ['', 'usable', 'unusable', 'uncertain'];
  function blank(id) { return { review_id:id, marker_A_call:'', marker_B_call:'', segmentation_usable:'', reason:'', reviewed_at:'', updated_at:'' }; }
  function ready(r) { return !!(r.marker_A_call && r.marker_B_call && r.segmentation_usable); }
  function complete(r) { return ready(r) && !!r.reviewed_at; }
  function txt(x, max=4000) { if (typeof x !== 'string' || x.length>max) throw Error('文字欄位格式或長度不符。'); return x; }
  function csvCell(v) {
    let s=String(v??'');
    if (/^[\s]*[=+\-@\t\r]/.test(s)) s="'"+s;
    return '"'+s.replace(/"/g,'""')+'"';
  }
  function csv(rows,cols) { return '\ufeff'+[cols.map(csvCell).join(','),...rows.map(r=>cols.map(c=>csvCell(r[c])).join(','))].join('\r\n'); }
  function pack(p, data, qa=false) {
    return {schema:'stainquant-manual-review/v1',source_kind:qa?'qa_test':'user_manual',dataset_id:data.id,dataset_signature:data.signature,exported_at:new Date().toISOString(),reviewer:{id:p.reviewer_id,name:p.name,type:qa?'test':'human_self_review'},records:data.cards.map(c=>({...p.records[c.review_id],image_sha256:c.sha256})),annotations:p.annotations,scan_reviewed_at:p.scan_reviewed_at||'',events:p.events||[],scope:'development_review; points are not instance masks; no automatic accuracy claim'};
  }
  function parseBackup(text,data,qa=false) {
    if (text.length>5e6) throw Error('備份檔超過5MB。');
    let x;try{x=JSON.parse(text);}catch{throw Error('無法讀取JSON備份。');}
    if(x.schema!=='stainquant-manual-review/v1'||x.dataset_id!==data.id||x.dataset_signature!==data.signature) throw Error('這份備份不屬於目前資料集或版本。');
    if(x.source_kind!==(qa?'qa_test':'user_manual')||x.reviewer?.type!==(qa?'test':'human_self_review')) throw Error('只接受本介面的使用者備份；AI或測試紀錄不能混入。');
    const name=txt(x.reviewer.name,80).trim(),reviewer_id=txt(x.reviewer.id,160);if(!name||!reviewer_id)throw Error('備份缺少核對者資訊。');
    if(!Array.isArray(x.records)||x.records.length!==data.cards.length)throw Error('備份的核對項目數量不符。');
    const byId=new Map(data.cards.map(c=>[c.review_id,c]));const records=Object.create(null);
    for(const r of x.records){
      if(!byId.has(r.review_id)||records[r.review_id])throw Error('備份有重複或不明的細胞ID。');
      if(r.image_sha256!==byId.get(r.review_id).sha256)throw Error('圖卡版本不符。');
      if(!CALLS.includes(r.marker_A_call)||!CALLS.includes(r.marker_B_call)||!SEG.includes(r.segmentation_usable))throw Error('判讀選項格式不符。');
      const v={review_id:r.review_id,marker_A_call:r.marker_A_call,marker_B_call:r.marker_B_call,segmentation_usable:r.segmentation_usable,reason:txt(r.reason),reviewed_at:txt(r.reviewed_at,80),updated_at:txt(r.updated_at,80)};
      if(v.reviewed_at&&(!ready(v)||!Number.isFinite(Date.parse(v.reviewed_at))))throw Error('備份含有未完成卻被標記完成的項目。');
      records[r.review_id]=v;
    }
    if(!Array.isArray(x.annotations)||x.annotations.length>5000)throw Error('圈選修正格式不符。');
    const seen=new Set(),candidateIds=new Set(data.candidates.map(c=>c.id));
    const annotations=x.annotations.map(a=>{
      const id=txt(a.id,160);if(seen.has(id))throw Error('修正標記ID重複。');seen.add(id);
      if(!['missed_point','flag_false_positive'].includes(a.type))throw Error('修正標記類別不符。');
      if(!Number.isFinite(a.x)||!Number.isFinite(a.y)||a.x<0||a.x>=data.width||a.y<0||a.y>=data.height)throw Error('修正座標超出影像。');
      if(a.type==='flag_false_positive'&&!candidateIds.has(a.candidate_id))throw Error('找不到被標記的原始候選。');
      return {id,type:a.type,x:a.x,y:a.y,candidate_id:a.type==='flag_false_positive'?a.candidate_id:null,note:txt(a.note||''),created_at:txt(a.created_at,80)};
    });
    const scan_reviewed_at=txt(x.scan_reviewed_at||'',80);if(scan_reviewed_at&&!Number.isFinite(Date.parse(scan_reviewed_at)))throw Error('整區核對時間不符。');
    if(!Array.isArray(x.events)||x.events.length>30000)throw Error('變更紀錄格式不符。');
    const events=x.events.map(e=>({at:txt(e.at,80),action:txt(e.action,80),target:txt(e.target,160),before:txt(e.before||'',5000),after:txt(e.after||'',5000)}));
    return {reviewer_id,name,records,annotations,scan_reviewed_at,events};
  }
  function csvRecords(p,data,qa=false){return data.cards.map(c=>{
    const r=p.records[c.review_id];return {...r,reviewer:p.name,review_date:r.reviewed_at,reviewer_id:p.reviewer_id,reviewer_type:qa?'test':'human_self_review',dataset_id:data.id,image_sha256:c.sha256,record_status:complete(r)?'reviewed':'draft'};
  });}
  const api={blank,ready,complete,csv,pack,parseBackup,csvRecords};
  if(typeof module!=='undefined'&&module.exports)module.exports=api;else root.ReviewCore=api;
})(typeof window!=='undefined'?window:this);
