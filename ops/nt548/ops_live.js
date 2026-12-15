// Local controls for the NT548 demonstration.
const controls=el('runner');
controls.style.display='block';
controls.innerHTML='<div class="row"><div class="modes" style="margin:0"><span class="chip ok">Máy cục bộ · NT548</span><span id="connection" class="chip quiet">Đang kết nối…</span></div><div id="tools" class="row"></div></div><div id="activity"></div>';
let live={},last='',active='',lastMode='',lastCloud='',seenRows=-1,fetching=false;
const savedAnswers={};
const api=(key,method='GET')=>fetch('/api/'+key,{method,cache:'no-store',headers:{'X-Demo':ticket}});
function tools(){
 if(window.cachedDemo)return;
 const list=tab==='database'?[...(live.enabled&&!live.checking?[['refresh','Đo ngay']]:[]),...(live.history?.length?[['database','Luna giải thích']]:[])]:tab==='aws'?[]:tab==='dataops'?[['data','Chạy 5 bước DataOps']]:[['canary','Tạo lỗi 5xx và rollback'],[sample,'Luna giải thích']];
 const id=tab+sample+String(!!live.busy)+list.length;
 if(active===id)return;
 active=id;
 el('tools').innerHTML=list.map(([code,label])=>'<button class="primary" data-live="'+code+'" '+(live.busy?'disabled style="opacity:.55;cursor:wait"':'')+'>'+label+'</button>').join('');
}
const stages={starting:'Đang khởi tạo',baseline:'Đo mức ban đầu',wait:'Chờ đủ 50 yêu cầu ở Green',rollback:'Bộ kiểm tra yêu cầu rollback',verify:'Đã chuyển về Blue · Đang xác minh',recovered:'Đã khôi phục · 200 yêu cầu sau rollback đều thành công'};
function canaryBox(s){
 const details=s.phase==='recovered'||s.phase==='verify'||s.phase==='rollback';
 return '<section class="panel spaced"><div class="row"><h2>Canary cục bộ · Lỗi 5xx trên Green</h2>'+chip(stages[s.phase]||'Đang chạy',s.phase==='recovered'?'ok':'warn')+'</div>'+
 '<div class="modes">'+chip('Blue '+(100-s.weight)+'%')+chip('Green '+s.weight+'%','ok')+chip('Lỗi Green '+s.faults+' / '+s.green,'warn')+
 chip('Tỷ lệ lỗi '+(s.green?fmt(100*s.faults/s.green)+'%':'—'),'quiet')+'</div>'+
 '<div id="batches" style="display:flex;align-items:end;gap:5px;margin:14px 0 4px;height:58px"></div>'+
 '<div class="line"><small>Mỗi cột là 50 yêu cầu mô phỏng. Cam có lỗi, xanh không lỗi.</small><strong>'+s.points.length*50+' yêu cầu</strong></div>'+
 (details?'<div class="callout">Green vượt ngưỡng lỗi 2% và hơn 2 lần tỷ lệ lỗi của Blue. Bộ kiểm soát canary đã chọn rollback. '+esc(s.reason)+'</div>':'')+
 '<small>Quyết định do canary_watch.py thực hiện trên HTTP mô phỏng. Chỉ thay đổi trọng số trong bài thử, không sửa AWS.</small></section>';
}
function database(){
 if(tab!=='aws')return;
 if(live.history?.length){
  if(!el('pg-live'))el('body').insertAdjacentHTML('afterbegin','<div id="pg-live" class="callout" style="margin-bottom:16px"><span></span> <button data-tab="database">Xem PostgreSQL →</button></div>');
  const v=live.history.at(-1);
  const source=(live.dbMode==='live'?'SSM và S3':'Bản lưu trên máy')+' lúc '+v.tested.slice(11)+' · '+(v.DbCheckFailures==null?'Thiếu kết quả kiểm tra':fmt(v.DbCheckFailures)+' lỗi DB')+' · '+(v.backup_hours==null?'Thiếu tuổi bản sao':'Tuổi bản sao '+fmt(v.backup_hours)+' giờ')+'.';
  const status=!live.enabled?'':!live.publish?' Chế độ chỉ đọc.':live.mode!=='live'||live.dbMode!=='live'?' Đang chờ kết nối lab.':live.publishError?' Gửi lên CloudWatch thất bại, sẽ thử lại.':' Gửi chỉ số lên CloudWatch mỗi giờ khi có số liệu.';
  el('pg-live').querySelector('span').textContent=source+status;
  return;
 }
 if(!live.db||el('pg-live'))return;
 const db=live.db,m=db.metrics;
 el('body').insertAdjacentHTML('afterbegin','<section id="pg-live" class="panel" style="margin-bottom:16px"><div class="row"><h2>PostgreSQL · Số liệu đọc trực tiếp từ lab</h2>'+chip('Đã lưu · '+db.tested+' UTC+7','quiet')+'</div><div class="modes">'+
 [fmt(m[0])+' MB',m[1]+' bảng',m[2]+' kết nối',m[3]+' index không hợp lệ',m[4]+' khóa ngoại chưa xác thực',m[5]+' phiên chờ trong giao dịch trên 5 phút'].map(t=>chip(t,'quiet')).join('')+
 (db.backupObjects!=null?chip('S3 db-backup/ · '+db.backupObjects+' tệp',db.backupObjects?'quiet':'warn'):'')+'</div></section>');
}
function paint(){
 const s=live;
 if(!s.mode)return;
 tools();
 database();
 if(tab==='aws'&&s.mode==='live'){
  const caption=document.querySelector('#body .grid .caption');
  if(caption)caption.textContent='CloudWatch cập nhật theo phút. Khoảng trống biểu thị thiếu mẫu. Đường nét đứt của Green có thể trùng với Blue.';
  const badge=document.querySelector('#body .head .chip');
  if(badge)badge.textContent='CloudWatch · Đang cập nhật';
 }
 if(tab==='aiops'){
  const ruleNote=document.querySelector('#body .analysis small');
  if(ruleNote)ruleNote.textContent='Khung này dùng thống kê, ML và luật. Nút Luna gửi riêng bằng chứng của ca mô phỏng tới 9Router. Mẫu canary cục bộ là một bài thử độc lập.';
 }
 const box=el('activity');
 let html='';
 if(s.busy)html='<p style="margin-top:10px">Đang chạy · '+(s.action==='data'?'DataOps '+s.rows.length+'/5':s.action==='canary'?'Canary':s.action==='database'?'Luna phân tích PostgreSQL':'Luna phân tích dữ liệu mô phỏng qua 9Router')+' · '+s.started+'</p>';
 if(tab==='database'&&s.checking)html+='<small>Đang đọc chỉ số từ lab…</small>';
 if(s.error)html='<div class="callout spaced">Chưa hoàn tất lượt '+esc(s.action)+'. '+(cases[s.action]?'Kiểm tra 9Router và tài khoản Free. Phần giải thích theo luật vẫn có sẵn.':'Kiểm tra nhật ký chạy thử.')+'</div>';
 if(tab==='aiops'){
  if(s.action==='canary'&&!s.error)html+=canaryBox(s);
  const a=savedAnswers[sample];
  if(a)html+='<div class="callout spaced"><strong>Luna · '+cases[sample]+' · Phân tích đã lưu từ dữ liệu mô phỏng</strong>'+esc(a.summary)+a.hypotheses.map(h=>'<div style="margin-top:6px">• '+esc(h.text)+' <b>['+esc(h.evidence.join(', '))+']</b></div>').join('')+'</div>';
 }
 if(tab==='dataops'&&s.action==='data'){
  html+='<section class="panel spaced"><div class="row"><h2>Kiểm tra trong thư mục tạm</h2>'+chip(s.done?'Hoàn thành · '+s.done:s.error?'Chưa hoàn tất':'Đang kiểm tra',s.done?'ok':'quiet')+'</div><div class="modes">'+s.rows.map((r,i)=>'<button data-step="'+i+'">'+steps[i]+' · '+(r.blocked?'Chặn':'Đạt')+' · '+r.active+' nơi</button>').join('')+'</div><small>Trong lúc kiểm tra, biểu đồ bên dưới hiển thị lần chạy hoàn tất gần nhất.</small></section>';
 }
 if(html!==last){
  box.innerHTML=html;last=html;
  if(el('batches'))el('batches').innerHTML=Array.from({length:16},(_,i)=>'<div style="flex:1;border-radius:4px;height:'+(s.points[i]?54:14)+'px;background:'+(i>=s.points.length?'#e4eaf1':s.points[i]?red:green)+'" title="Lô '+(i+1)+' · '+(s.points[i]??'—')+' lỗi"></div>').join('');
 }
}
async function sync(){
 if(fetching)return;
 fetching=true;
 try{
 let s=window.cachedDemo;
 if(!s){const res=await api('state');if(!res.ok)throw Error();s=await res.json()}
 live=s;
 if(s.saved)for(const [k,v] of Object.entries(s.saved))if(v)savedAnswers[k]=v;
 if(s.answer&&s.done)savedAnswers[s.action]=s.answer;
 updateDb();
 if(s.aws&&lastCloud!==s.aws.end){D.aws=s.aws;lastCloud=s.aws.end;if(tab==='aws')render()}
 if(s.action==='data'&&s.done&&s.rows.length===5&&seenRows!==s.done){D.data=s.rows;seenRows=s.done;if(tab==='dataops'){step=4;render()}}
 if(tab==='dataops'&&seenRows!==-1)el('stamp').textContent='Lần chạy DataOps · '+seenRows+' (UTC+7)';
 const c=el('connection');
 c.className='chip '+(s.mode==='live'?'ok':'quiet');
 c.textContent=({live:'AWS · Đọc mỗi phút',connecting:'Đang kết nối AWS',offline:'AWS · Dùng bản đã lưu'})[s.mode]+(D.aws?' · '+D.aws.end.slice(11,16):'');
 paint();
 }catch(e){el('connection').textContent='Mất kết nối máy chủ · Thử tải lại trang';el('connection').className='chip warn'}
 finally{fetching=false}
}
document.addEventListener('click',async e=>{
 const b=e.target.closest('[data-live]');
 if(b){
  b.disabled=true;
  try{const res=await api(b.dataset.live,'POST');if(!res.ok)throw Error();await sync()}
  catch{b.disabled=false;el('connection').textContent='Không bắt đầu được. Kiểm tra lượt đang chạy.'}
 }else paint();
});
async function watch(){await sync();if(!window.cachedDemo)setTimeout(watch,live.busy?320:2600)}
// The database panel is available on the local console, including in offline mode.
const dbNav=document.createElement('button');
dbNav.dataset.tab='database';dbNav.textContent='PostgreSQL';
document.querySelector('nav').insertBefore(dbNav,document.querySelector('[data-tab="aws"]'));
if(location.hash==='#database')tab='database';
let dbChoice='connections',dbVersion='';
const dbPlots={connections:'Kết nối',commits_delta:'Giao dịch',size_mb:'Dung lượng',cache_pct:'Bộ đệm',dead_rows:'Dòng chết',DbCheckWarnings:'Kiểm tra'};
const dbLegend={connections:['Kết nối','Đang chạy','active'],commits_delta:['Commit','Rollback','rollbacks_delta'],size_mb:['Dung lượng (MiB)'],cache_pct:['Tỷ lệ trúng bộ đệm (%)'],dead_rows:['Ước tính dòng chết'],DbCheckWarnings:['Cảnh báo','Lỗi','DbCheckFailures']};
const dbState=()=>live.dbMode==='live'?'Đang cập nhật':live.dbMode==='connecting'?'Đang kết nối':'Bản lưu cục bộ';
function dbAnalysis(a){
 if(!a)return '<div class="callout">Chọn “Luna giải thích” để phân tích các chỉ số tổng hợp của mẫu gần nhất. Chỉ số và lịch sử vẫn xem được khi mất mạng.</div>';
 return '<div class="tag">Luna · Phân tích đã lưu</div><h2>Mẫu '+esc(a.tested)+'</h2><p>'+esc(a.summary)+'</p>'+
 a.hypotheses.map(h=>'<div class="callout spaced">'+esc(h.text)+' <b>['+esc(h.evidence.join(', '))+']</b></div>').join('')+
 '<details><summary>Số liệu đã gửi Luna</summary>'+Object.entries(a.facts).map(([k,v])=>'<div class="proof"><b>'+esc(k)+'</b> '+esc(v)+'</div>').join('')+'</details>';
}
function drawDatabase(){
 const all=live.history||[],v=all.at(-1);
 const heading=head('Sức khỏe PostgreSQL',v?'Lần đo '+esc(v.tested)+' (UTC+7) · '+all.length+' mẫu trên máy':'Chưa lấy được mẫu từ lab.',chip(dbState(),live.dbMode==='live'?'ok':'quiet'));
 if(!v){el('body').innerHTML=heading+'<div class="panel">Khi lab khả dụng, hệ thống sẽ đọc số liệu từ PostgreSQL qua Blue. Không tạo mẫu giả khi chưa có kết nối.</div>';return}
 const byTime=all.slice(-60),def=dbLegend[dbChoice],a=savedAnswers.database;
 const fields=[dbChoice,def[2]].filter(Boolean),colors=[blue,green];
 const entries=fields.map((k,i)=>[def[i],byTime.map(x=>x[k]??null),colors[i]]);
 const detail=dbChoice==='commits_delta'?'Số giao dịch giữa hai lần đo. Tính cả truy vấn giám sát. Bỏ qua khoảng ngắt trên 150 giây và lần khởi động lại.':'Mỗi điểm là một lần đo thực tế. Trục ngang theo thứ tự mẫu, không nội suy trong thời gian lab tắt.';
 const ok=v.DbCheckFailures===0,issues=v.DbCheckWarnings>0;
 const coverage=v.unknown==null?'Thiếu kết quả db_check':v.unknown?fmt(v.unknown)+' mục chưa xác minh':fmt(v.checks)+' mục đã kiểm tra';
 const btree=v.btree_total!=null?fmt(v.btree_total)+' chỉ mục · '+fmt(v.btree_errors)+' lỗi':v.amcheck?'Đã chạy':v.amcheck===0?'Chưa bật trong lần đo này':'Thiếu kết quả kiểm tra';
 el('body').innerHTML=heading+
 '<div class="stats">'+stat('Kết nối tới DB',fmt(v.connections),dark,fmt(v.active)+' đang chạy · không tính đầu dò')+
 stat('Dung lượng',fmt(v.size_mb)+' MiB',dark,fmt(v.tables)+' bảng người dùng')+
 stat('Lỗi / Cảnh báo',fmt(v.DbCheckFailures)+' / '+fmt(v.DbCheckWarnings),!ok||issues?red:green,coverage)+
 stat('Bản dump trên S3',fmt(v.dumps),v.dumps?green:red,v.dumps==null?'Không đọc được metadata':v.dumps?'Tuổi file mới nhất '+fmt(v.backup_hours)+' giờ':'Chưa có tệp .dump')+'</div>'+
 '<div class="grid"><div class="panel"><div class="btns">'+options(dbPlots,dbChoice,'dbmetric')+'</div>'+
 '<h2>'+def[0]+' · '+byTime.length+' mẫu gần nhất</h2><div id="plot" class="chart"></div><div class="key">'+entries.map(([t,,c])=>legend(t,c)).join('')+'</div><p class="caption">'+detail+'</p>'+
 row('Tỷ lệ trúng bộ đệm lũy kế',fmt(v.cache_pct)+(v.cache_pct==null?'':'%'))+row('Đang đợi khóa / giao dịch nghỉ trên 5 phút',fmt(v.waiting)+' / '+fmt(v.idle_tx))+
 row('Commit / rollback trong '+fmt(v.seconds)+' giây gần nhất',fmt(v.commits_delta)+' / '+fmt(v.rollbacks_delta))+'</div>'+
 '<section class="panel analysis">'+(a&&a.tested!==v.tested?'<p class="callout">Luna đã phân tích mẫu cũ. Các số ở đầu trang thuộc lần đo mới nhất.</p>':'')+dbAnalysis(a)+'<small>Luna chỉ nhận chỉ số tổng hợp. Phần giải thích gắn với thời điểm ghi trên thẻ.</small></section></div>'+
 '<div class="grid spaced"><section class="panel"><h2>Chất lượng dữ liệu · db_check</h2>'+
 row('Hành trình ghim bản khác với bản Blue hiện tại',fmt(v.other_release))+row('Bản ghi mồ côi',fmt(v.DbOrphanRows))+row('Migration đang chờ',fmt(v.DbPendingMigrations))+
 row('Chỉ mục không hợp lệ / khóa ngoại chưa xác thực',fmt(v.invalid_indexes)+' / '+fmt(v.unvalidated_fk))+
 row('Kiểm tra B-tree bằng amcheck',btree)+'<small>Đối chiếu các hành trình cập nhật trong 7 ngày qua với phiên bản đang chạy trên Blue. Cảnh báo khác phiên bản chưa chứng minh mất dữ liệu.</small></section>'+
 '<section class="panel"><h2>Khả năng phục hồi</h2>'+row('Số bản sao trên S3',fmt(v.dumps))+
 row('Tệp SHA-256 đi kèm bản mới nhất',v.checksum==null?'—':v.checksum?'Có':'Thiếu')+
 '<small>Đầu dò chỉ đọc thông tin tệp. Để kiểm tra nội dung, cần đối chiếu SHA-256 và khôi phục vào DB riêng.</small>'+
 '<div class="callout">Biểu đồ và kết quả Luna được lưu trên máy. Khi AWS mất kết nối, trang giữ nguyên thời điểm đo cuối và tự thử lại khi bật chế độ AWS.</div></section></div>';
 if(byTime.length>1)chart(entries,i=>byTime[i].tested.slice(11),null);
 else el('plot').innerHTML='<p>Đã có một mẫu. Biểu đồ xuất hiện sau lần lấy mẫu tiếp theo.</p>';
 el('stamp').textContent='PostgreSQL · Đọc qua SSM · '+(live.enabled?'Chu kỳ đo khoảng 60 giây':'Bản lưu ngoại tuyến');
}
function updateDb(){
 const id=[live.history?.at(-1)?.epoch,live.dbMode,savedAnswers.database?.generated,dbChoice].join('-');
 if(tab==='database'&&(id!==dbVersion||!el('body').querySelector('[data-dbmetric]'))){dbVersion=id;render()}
 if(live.lastData?.tested&&live.lastData.rows?.length===5&&seenRows!==live.lastData.tested){
  D.data=live.lastData.rows;seenRows=live.lastData.tested;if(tab==='dataops')render();
 }
}
document.addEventListener('click',e=>{
 const b=e.target.closest('[data-dbmetric]');
 if(b){dbChoice=b.dataset.dbmetric;updateDb()}
});
window.addEventListener('hashchange',()=>{
 const dest=location.hash.slice(1);
 if(['aiops','dataops','aws','database'].includes(dest)&&dest!==tab){tab=dest;render();paint()}
});
watch();
