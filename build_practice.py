"""Regenerate the self-contained study page after editing practice_bank.txt."""
from pathlib import Path
import json
from practice_bank import ROWS
from answer_layout import points

PAGE = r"""<!doctype html>
<html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Embedded systems · Interview practice</title>
<style>
*{box-sizing:border-box}body{background:#081726;color:#f5f7fa;margin:auto;padding:36px 20px;max-width:1040px;font:16px/1.55 'Segoe UI',sans-serif}
h1,h2,p{margin:0}h1{font-size:clamp(25px,5vw,40px);letter-spacing:-1.3px}h2{font-size:clamp(24px,4vw,32px);line-height:1.25;margin:16px 0 24px}
small,.dim,footer{color:#aec2d6}strong,a{color:#78e4c6}header,nav,.bar{display:flex;align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap}
nav{margin:28px 0 16px}input,select,button{min-width:0;color:inherit;background:#122b42;border:1px solid #375067;border-radius:9px;padding:11px 13px;font:inherit;font-size:14px}
input{flex:2;min-width:180px}select{max-width:100%}button{cursor:pointer;font-weight:600}button:hover,select:hover{border-color:#78e4c6}
button.primary{background:#8cedcf;color:#09202c}article{background:#11263b;border:1px solid #294763;border-radius:18px;padding:clamp(16px,4vw,38px)}
#cues{display:flex;flex-wrap:wrap;gap:8px;margin-bottom:22px}#cues span{color:#98f1d4;background:#133b42;border-radius:7px;padding:6px 12px}
#answer{font-size:19px;margin:20px 0;padding-top:18px;border-top:1px solid #365166}#answer ol{padding-left:1.7em;margin:8px 0 18px}#answer li{padding-left:5px;margin-bottom:9px}#answer li::marker{color:#98f1d4;font-weight:600}#related,footer{font-size:14px;margin-top:16px}
progress{accent-color:#79dbbf;width:100%;height:6px;display:block;margin:16px 0}footer{margin-top:30px}footer a{margin-right:12px}
details{margin-top:20px}summary{cursor:pointer}#index button{width:100%;text-align:left;margin-top:5px}button:disabled{opacity:.55}
</style>
<header><div><strong>ENGINEERING &nbsp; / &nbsp; ECE</strong><h1>Embedded systems interview practice</h1></div><small id="count"></small></header>
<p class="dim">Answer aloud from the three cues. Then reveal the answer and check your reasoning.</p>
<nav><input id="search" aria-label="Search by question or keyword" placeholder="Search I2C, RTOS, ADCS…"><select id="section" aria-label="Topic"><option value="">All topics</option></select>
<select id="level" aria-label="Difficulty"><option value="">All levels</option><option>Basic</option><option>Intermediate</option><option>Advanced</option></select>
<select id="language" aria-label="Answer language"><option>Hinglish</option><option>English</option><option>Both</option></select></nav>
<article aria-live="polite"><div class="bar"><strong id="topic"></strong><small id="position"></small></div><progress id="progress"></progress>
<h2 id="question"></h2><div id="cues"></div><div class="bar"><button id="reveal" class="primary">Show answer</button><div><button id="prev">Back</button> <button id="random">Shuffle</button> <button id="next">Next →</button></div></div>
<div id="answer" hidden></div><p class="dim" id="related"></p></article>
<details id="list"><summary>Browse matching questions</summary><div id="index"></div></details>
<footer>Sample engineering questions for independent practice.<br>
<a href="https://www.nxp.com/docs/en/user-guide/UM10204.pdf">NXP I2C manual</a>
<a href="https://www.freertos.org/media/2018/FreeRTOS_Reference_Manual_V10.0.0.pdf">FreeRTOS</a>
<a href="https://www.nasa.gov/smallsat-institute/sst-soa/">NASA SmallSat</a></footer>
<script>
const cards=__CARDS__, el=id=>document.getElementById(id);
let rows=cards, i=0;
const put=(id,s)=>el(id).textContent=s;
function add(id,tag,s){const n=document.createElement(tag);n.textContent=s;el(id).append(n);return n}
for(const s of new Set(cards.map(r=>r.section)))add('section','option',s);
function show(){
 const r=rows[i];
 put('topic',r?r.level+'  /  '+r.section:'No matches');
 put('position',r?(i+1)+' of '+rows.length:'');
 el('progress').max=rows.length||1;el('progress').value=r?i+1:0;
 put('question',r?r.title:'Try a different term or clear your filters.');
 put('cues','');put('answer','');el('answer').hidden=true;put('reveal','Show answer');
 for(const id of ['prev','next','random','reveal'])el(id).disabled=!r;
 put('related',r?'Also asked as “'+r.aliases[1]+'”':'');
 if(!r)return;
 for(const c of r.cues)add('cues','span',c);
 for(const [lang,items] of [['English',r.answer],['Hinglish',r.answer_hinglish]]){
   const choice=el('language').value;
   if(choice!=='Both' && choice!==lang)continue;
   if(choice==='Both')add('answer','strong',lang);
   const list=add('answer','ol','');
   for(const item of items){const li=document.createElement('li');li.textContent=item;list.append(li)}
 }
}
function filter(){
 const words=el('search').value.toLowerCase().trim().split(/\s+/);
 rows=cards.filter(r=>['level','section'].every(k=>!el(k).value||el(k).value===r[k])&&words.every(w=>[...r.aliases,...r.cues].join(' ').toLowerCase().includes(w)));
 i=0;put('index','');rows.forEach((r,j)=>add('index','button',r.title).onclick=()=>{i=j;show();el('list').open=false;window.scrollTo(0,0)});
 show();
}
put('count',cards.length+' questions · English + Hinglish');
for(const k of ['search','section','level'])el(k).oninput=filter;
el('language').onchange=()=>{const open=!el('answer').hidden;show();if(open)el('reveal').click()};
el('reveal').onclick=()=>{const n=el('answer');n.hidden=!n.hidden;put('reveal',n.hidden?'Show answer':'Hide answer')};
el('next').onclick=()=>{i=(i+1)%rows.length;show()};
el('prev').onclick=()=>{i=(i+rows.length-1)%rows.length;show()};
el('random').onclick=()=>{i=(i+1+Math.floor(Math.random()*(rows.length-1)))%rows.length;show()};
filter();
</script></html>"""
if __name__ == '__main__':
    cards = [dict(r, answer=list(points(r['answer'])), answer_hinglish=list(points(r['answer_hinglish']))) for r in ROWS]
    data = json.dumps(cards,ensure_ascii=False).replace('</','<\\/')
    Path(__file__).with_name('Practice.html').write_text(PAGE.replace('__CARDS__',data),encoding='utf8')
