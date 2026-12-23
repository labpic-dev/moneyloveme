const CORS = {
  "Access-Control-Allow-Origin": "*",
  "Access-Control-Allow-Methods": "GET, POST, PUT, DELETE, OPTIONS",
  "Access-Control-Allow-Headers": "content-type, accept"
};
const VOXCPM_BASE = "https://openbmb-voxcpm-demo.hf.space";
const MAX_AUDIO_BYTES = 12 * 1024 * 1024;

function json(data, status = 200) {
  return new Response(JSON.stringify(data), {
    status,
    headers: { ...CORS, "Content-Type": "application/json" }
  });
}
function rpc(id, result) {
  return json({ jsonrpc: "2.0", id, result });
}
function err(id, code, message) {
  return json({ jsonrpc: "2.0", id, error: { code, message } });
}
function bytesToBase64(bytes) {
  let binary = "";
  const data = new Uint8Array(bytes);
  for (let offset = 0; offset < data.length; offset += 0x8000) {
    binary += String.fromCharCode(...data.subarray(offset, offset + 0x8000));
  }
  return btoa(binary);
}
function decodeBase64Audio(value) {
  if (typeof value !== "string" || !value.trim()) throw new Error("ไม่พบข้อมูลไฟล์เสียงอ้างอิง");
  const cleaned = value.replace(/^data:audio\/[^;]+;base64,/i, "").replace(/\s/g, "");
  if (cleaned.length > Math.ceil(MAX_AUDIO_BYTES * 4 / 3) + 8) {
    throw new Error("ไฟล์เสียงมีขนาดเกิน 12 MB");
  }
  let binary;
  try {
    binary = atob(cleaned);
  } catch {
    throw new Error("ข้อมูลไฟล์เสียงไม่ใช่ Base64 ที่ถูกต้อง");
  }
  if (binary.length === 0 || binary.length > MAX_AUDIO_BYTES) {
    throw new Error("ไฟล์เสียงว่างเปล่าหรือมีขนาดเกิน 12 MB");
  }
  const bytes = new Uint8Array(binary.length);
  for (let i = 0; i < binary.length; i++) bytes[i] = binary.charCodeAt(i);
  return bytes;
}
function normalizeMimeType(mimeType, filename) {
  const ext = String(filename || "").toLowerCase().split(".").pop();
  if (mimeType && ["audio/wav", "audio/x-wav", "audio/mpeg", "audio/mp3", "audio/flac", "audio/x-flac"].includes(mimeType.toLowerCase())) {
    return mimeType.toLowerCase();
  }
  if (ext === "mp3") return "audio/mpeg";
  if (ext === "flac") return "audio/flac";
  return "audio/wav";
}
async function uploadReferenceAudio(base64, mimeType, filename) {
  const bytes = decodeBase64Audio(base64);
  const safeName = String(filename || "voice-reference.wav").replace(/[\\/\r\n\0]/g, "_").slice(0, 120);
  const contentType = normalizeMimeType(mimeType, safeName);
  const form = new FormData();
  form.append("files", new Blob([bytes], { type: contentType }), safeName);

  const response = await fetch(`${VOXCPM_BASE}/gradio_api/upload`, {
    method: "POST",
    body: form
  });
  if (!response.ok) {
    const details = (await response.text()).slice(0, 500);
    throw new Error(`อัปโหลดเสียงเข้า VoxCPM2 ไม่สำเร็จ (HTTP ${response.status}) ${details}`);
  }
  const uploaded = await response.json();
  const file = Array.isArray(uploaded) ? uploaded[0] : uploaded;
  const path = typeof file === "string" ? file : file?.path || file?.name;
  if (!path) throw new Error("VoxCPM2 รับไฟล์แล้วแต่ไม่ส่งตำแหน่งไฟล์กลับมา");

  return {
    path,
    url: typeof file === "object" ? file.url ?? null : null,
    size: bytes.byteLength,
    orig_name: safeName,
    mime_type: contentType,
    meta: { _type: "gradio.FileData" }
  };
}
function extractCompletedPayload(streamText) {
  let currentEvent = "";
  let dataLines = [];
  const chunks = streamText.split(/\r?\n/);
  for (const line of chunks) {
    if (line.startsWith("event:")) currentEvent = line.slice(6).trim();
    else if (line.startsWith("data:")) dataLines.push(line.slice(5).trim());
    else if (line === "") {
      if (currentEvent === "complete" && dataLines.length) return JSON.parse(dataLines.join("\n"));
      if (currentEvent === "error") throw new Error(dataLines.join("\n") || "VoxCPM2 generation error");
      currentEvent = "";
      dataLines = [];
    }
  }
  if (currentEvent === "complete" && dataLines.length) return JSON.parse(dataLines.join("\n"));
  if (currentEvent === "error") throw new Error(dataLines.join("\n") || "VoxCPM2 generation error");
  throw new Error("VoxCPM2 ไม่ส่งผลลัพธ์เสียงกลับมาครบถ้วน");
}
function splitThaiText(text,maxChars=420,maxSentences=3){
 const input=String(text||"").replace(/\r/g,"").trim();
 if(!input)return [];
 let sentences=[];
 try{
  const seg=new Intl.Segmenter("th",{granularity:"sentence"});
  sentences=[...seg.segment(input)].map(x=>x.segment.trim()).filter(Boolean);
 }catch{}
 if(!sentences.length)sentences=[input];
 const makeUnits=(value,limit=140)=>{
  const units=[];let part="";
  try{
   const words=new Intl.Segmenter("th",{granularity:"word"});
   for(const item of words.segment(value)){
    const token=item.segment;
    if(part&&[...(part+token)].length>limit){units.push(part.trim());part=token;}
    else part+=token;
   }
  }catch{
   const chars=[...value];
   for(let i=0;i<chars.length;i+=limit)units.push(chars.slice(i,i+limit).join(""));
   return units;
  }
  if(part.trim())units.push(part.trim());
  return units.filter(Boolean);
 };
 // Thai scripts often omit sentence punctuation. Break a long unpunctuated passage
 // only at tokenizer word boundaries, then group two or three coherent text units.
 if(sentences.length===1&&[...input].length>180&&!/[.!?。！？\n]/u.test(input)){
  sentences=makeUnits(input,220);
 }
 const expanded=[];
 for(const sentence of sentences){
  if([...sentence].length>maxChars)expanded.push(...makeUnits(sentence,220));
  else expanded.push(sentence);
 }
 const chunks=[];let current=[],length=0;
 for(const sentence of expanded){
  const n=[...sentence].length;
  if(current.length&&(current.length>=maxSentences||length+n>maxChars)){
   chunks.push(current.join("").trim());current=[];length=0;
  }
  current.push(sentence);length+=n;
 }
 if(current.length)chunks.push(current.join("").trim());
 return chunks.filter(Boolean);
}
function concatenateWavBuffers(buffers){
 if(buffers.length===1)return buffers[0];const chunks=[];let fmt=null;
 for(const buffer of buffers){const bytes=new Uint8Array(buffer),v=new DataView(buffer);if(v.getUint32(0,false)!==0x52494646||v.getUint32(8,false)!==0x57415645)throw new Error("ผลลัพธ์ไม่ใช่ WAV จึงรวมเสียงหลายช่วงไม่ได้");let o=12,data=null;
 while(o+8<=bytes.length){const id=String.fromCharCode(...bytes.slice(o,o+4)),size=v.getUint32(o+4,true),b=o+8;if(b+size>bytes.length)break;if(id==="fmt "&&!fmt)fmt=bytes.slice(o,b+size+(size%2));if(id==="data")data=bytes.slice(b,b+size);o=b+size+(size%2);}
 if(!data||!fmt)throw new Error("ไม่พบข้อมูล WAV สำหรับรวมเสียง");chunks.push(data);}
 const total=chunks.reduce((n,b)=>n+b.length,0),h=new Uint8Array(12+fmt.length+8),v=new DataView(h.buffer);h.set(new TextEncoder().encode("RIFF"),0);h.set(new TextEncoder().encode("WAVE"),8);h.set(fmt,12);const d=12+fmt.length;h.set(new TextEncoder().encode("data"),d);v.setUint32(d+4,total,true);v.setUint32(4,h.length-8+total,true);const out=new Uint8Array(h.length+total);out.set(h);let p=h.length;for(const b of chunks){out.set(b,p);p+=b.length;}return out.buffer;
}
async function generateSpeech(args, env){
 const text=args.text.trim(),mode=args.clone_mode||"reference";if(!["design","reference","hifi"].includes(mode))throw new Error("ไม่รู้จักโหมดสร้างเสียงที่เลือก");
 const styleMap={
  clip_01:{instruction:"Lively, expressive and conversational Thai review delivery with natural reactions."},
  clip_02:{instruction:"Relaxed, clear and natural Thai conversational explanation."},
  clip_03:{instruction:"Clear, confident Thai step-by-step explanation in a natural conversational rhythm."},
  clip_04:{instruction:"Confident, energetic Thai product-review delivery with concise emphasis on key points."},
  clip_05:{instruction:"Warm, friendly and casual Thai recommendation delivery, speaking naturally to the listener."},
  baseline:{instruction:""}
 };
 const selectedStyle=mode==="design"?null:(styleMap[args.reference_style]||null);
 let ref=null;
 let styleRecord=null;
 if(mode!=="design" && !args.reference_audio_base64 && args.reference_style){
  const indexObject=await env.VOICE_BUCKET.get("voice-profiles/styles/index.json");
  if(!indexObject)throw new Error("ไม่พบ Style Index ใน R2");
  let styleIndex;
  try{styleIndex=await indexObject.json();}catch{throw new Error("อ่าน Style Index ใน R2 ไม่สำเร็จ");}
  styleRecord=(styleIndex.styles||[]).find(item=>item.key===args.reference_style);
  if(!styleRecord)throw new Error("ไม่พบสไตล์ "+args.reference_style+" ใน Style Index");
  if(!styleRecord.transcript)throw new Error("สไตล์นี้ยังไม่มี Transcript ที่ตรวจแก้แล้ว");
  const styleAudio=await env.VOICE_BUCKET.get(styleRecord.r2_key);
  if(!styleAudio)throw new Error("ไม่พบไฟล์เสียงตัวอย่างของ "+args.reference_style);
  ref=await uploadReferenceAudio(bytesToBase64(await styleAudio.arrayBuffer()),"audio/wav",args.reference_style+".wav");
 } else if(mode!=="design"){
  if(args.reference_audio_base64){
   ref=await uploadReferenceAudio(args.reference_audio_base64,args.reference_audio_mime_type,args.reference_audio_filename);
  }else{
   const saved=await env.VOICE_BUCKET.get("voice-profiles/user-primary.mp3");
   if(!saved)throw new Error("ไม่พบ My Voice ในคลังเสียงถาวร");
   ref=await uploadReferenceAudio(bytesToBase64(await saved.arrayBuffer()),"audio/mpeg","my-voice-primary.mp3");
   // Pair the permanent My Voice reference with its user-reviewed transcript for stable high-fidelity cloning.
   const primaryIndexObject=await env.VOICE_BUCKET.get("voice-profiles/styles/index.json");
   if(primaryIndexObject){
    const primaryIndex=await primaryIndexObject.json();
    const primaryTranscript=String(primaryIndex.primary_transcript||"").trim();
    if(primaryTranscript)styleRecord={transcript:primaryTranscript};
   }
  }
 }
 const transcript=styleRecord?String(styleRecord.transcript).trim():(mode==="hifi"?String(args.reference_transcript||"").trim():"");
 if(mode==="hifi"&&!transcript)throw new Error("โหมด High-Fidelity ต้องใส่ Transcript");
 const usePrompt=mode==="hifi"||!!styleRecord,styleInstruction=mode==="reference"?(selectedStyle?.instruction||""):"",userInstruction=String(args.voice_instruction||"").trim(),instruction=usePrompt?"":(mode==="design"?userInstruction:[styleInstruction,userInstruction].filter(Boolean).join(" ")),cfg=Math.max(1,Math.min(3,Number(args.cfg_value??1.6))),normalize=args.normalize_text!==false,denoise=args.denoise===true;
 async function one(part,attempt=0){
  try {
  const partCfg=[...part].length>=100?Math.min(cfg,1.55):cfg;
  // Official Gradio endpoint expects eight positional inputs.
  const data=[part,instruction,ref,usePrompt,transcript,partCfg,normalize,denoise],submit=await fetch(VOXCPM_BASE+"/gradio_api/call/generate",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({data})});
  if(!submit.ok)throw new Error("VoxCPM submit HTTP "+submit.status);const sub=await submit.json();if(!sub.event_id)throw new Error("VoxCPM2 ไม่มี event_id");
  const result=await fetch(VOXCPM_BASE+"/gradio_api/call/generate/"+encodeURIComponent(sub.event_id),{headers:{Accept:"text/event-stream"}});if(!result.ok)throw new Error("VoxCPM result HTTP "+result.status);
  let payload;try{payload=extractCompletedPayload(await result.text());}catch(e){if(/too long|tokens?.{0,30}2096|2096.{0,30}tokens/i.test(String(e.message||e)))throw new Error("TOKEN_LIMIT");throw e;}
  const file=Array.isArray(payload)?payload[0]:payload; if(file?.error){const message=String(file.error);if(/too long|tokens?.{0,30}2096|2096.{0,30}tokens/i.test(message))throw new Error("TOKEN_LIMIT");throw new Error(message);} const url=file?.url||(file?.path?VOXCPM_BASE+"/gradio_api/file="+file.path:null);if(!url)throw new Error("ไม่พบไฟล์เสียง");const response=await fetch(url);if(!response.ok)throw new Error("ดาวน์โหลดเสียงไม่สำเร็จ");const audio=await response.arrayBuffer();if(!audio.byteLength)throw new Error("ไฟล์เสียงว่าง");const headerMime=(response.headers.get("content-type")||"").split(";")[0].toLowerCase();const pathMime=String(file?.path||"").toLowerCase().endsWith(".mp3")?"audio/mpeg":String(file?.path||"").toLowerCase().endsWith(".flac")?"audio/flac":"audio/wav";const mimeType=headerMime.startsWith("audio/")?headerMime:(file?.mime_type||pathMime);return {buffer:audio,mimeType};
  } catch(error) { const msg=String(error?.message||error); if(/backend is busy|busy.*queue|queue.*busy|try again/i.test(msg)&&attempt<4){await new Promise(resolve=>setTimeout(resolve,3000*(attempt+1)));return one(part,attempt+1);} throw error; }
 }
 // Keep short Thai narration intact so the model can learn the natural phrase rhythm; only split longer scripts at sentence/word boundaries.
 // Split medium-length Thai scripts into coherent short requests to prevent VoxCPM2 from ending early.
 const initialParts=[text],audio=[];
 async function splitForRetry(part){
  const words=[...new Intl.Segmenter("th",{granularity:"word"}).segment(part)].map(x=>x.segment);
  const limit=Math.max(45,Math.floor([...part].length/2));let out=[],cur="";
  for(const w of words){if(cur&&[...cur+w].length>limit){out.push(cur.trim());cur=w;}else cur+=w;}
  if(cur.trim())out.push(cur.trim());
  if(out.length<2){const chars=[...part],mid=Math.ceil(chars.length/2);out=[chars.slice(0,mid).join(""),chars.slice(mid).join("")].filter(Boolean);}
  return out;
 }
 async function addAdaptive(part,depth=0){
  try{audio.push(await one(part));}
  catch(e){
   if(String(e.message||e)==="TOKEN_LIMIT"&&depth<5&&[...part].length>40){
    const smaller=await splitForRetry(part);
    if(smaller.length<2)throw e;
    for(const piece of smaller)await addAdaptive(piece,depth+1);
   }else if(String(e.message||e)==="TOKEN_LIMIT"){
    throw new Error("ข้อความส่วนนี้ยังเกินขีดจำกัดของ VoxCPM2 แม้แบ่งแล้ว");
   }else throw e;
  }
 }
 for(const part of initialParts)await addAdaptive(part);
 // Return each generated chunk separately so the client can crossfade and process audio safely.

 return {segments:audio.map(item=>({data:bytesToBase64(item.buffer),mimeType:item.mimeType}))};
}
const inputSchema = {
  type: "object",
  properties: {
    text: { type: "string", description: "ข้อความที่ต้องการให้พูด (1–1200 ตัวอักษร)" },
    voice_instruction: { type: "string", description: "คำสั่งควบคุมบุคลิกเสียงหรืออารมณ์ ใช้กับโหมดออกแบบเสียงและโคลนเสียงปกติ" },
    clone_mode: { type: "string", enum: ["design", "reference", "hifi"], description: "design=ออกแบบเสียงใหม่, reference=โคลนจากไฟล์อ้างอิง, hifi=โคลนแบบ High-Fidelity โดยใช้ transcript ของไฟล์อ้างอิง" },
    reference_style: { type: "string", enum: ["clip_01","clip_02","clip_03","clip_04","clip_05","baseline"], description: "ตัวอย่างจังหวะและอารมณ์จากคลิปของผู้พูดคนเดิม; ต้องอัปโหลด style bank ก่อน" },
    reference_audio_base64: { type: "string", description: "ไฟล์เสียงต้นฉบับที่เข้ารหัส Base64 (WAV/MP3/FLAC, ไม่เกิน 12 MB)" },
    reference_audio_mime_type: { type: "string" },
    reference_audio_filename: { type: "string" },
    reference_transcript: { type: "string", description: "ข้อความที่พูดตรงตามเสียงอ้างอิง ใช้เฉพาะโหมด hifi" },
    cfg_value: { type: "number", minimum: 1, maximum: 3 },
    inference_steps: { type: "integer", minimum: 1, maximum: 50 },
    normalize_text: { type: "boolean" },
    denoise: { type: "boolean" }
  },
  required: ["text"],
  additionalProperties: false
};


export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    if (request.method === "GET" && url.pathname === "/health") {
      return json({ status: "ok", service: "voxcpm-chat-tts", version: "1.2.0", cloning_modes: ["design", "reference", "hifi"] });
    }
    if (request.method === "GET" && url.pathname === "/style-bank-status") {
      const key = "voice-profiles/user-primary.mp3";
      const obj = await env.VOICE_BUCKET.head(key);
      const exists = !!obj;
      const indexObject = await env.VOICE_BUCKET.get("voice-profiles/styles/index.json");
      let index = {};
      if (indexObject) { try { index = await indexObject.json(); } catch { index = {}; } }
      const primaryTranscriptReady = !!String(index.primary_transcript || "").trim();
      const styles = Array.isArray(index.styles) ? index.styles : [];
      return json({
        ready: exists,
        primary_ready: exists,
        primary_transcript_ready: primaryTranscriptReady,
        high_fidelity_ready: exists && primaryTranscriptReady,
        style_controls_ready: true,
        style_count: styles.length,
        style_keys: styles.map(item => String(item.key || "")).filter(Boolean),
        missing: exists ? [] : [key],
        objects: [{ key, exists, size: obj?.size ?? null }]
      });
    }
    if (url.pathname === "/favorites" && request.method === "GET") {
      const obj = await env.VOICE_BUCKET.get("voice-profiles/favorites/index.json"); let items=[];
      if(obj){try{items=(await obj.json()).items||[]}catch{return json({error:"Favorites index is invalid"},500)}}
      return json({items});
    }
    if(url.pathname === "/favorites" && request.method === "POST"){
      let body;try{body=await request.json()}catch{return json({error:"Invalid JSON"},400)}
      if(!body.audio_base64)return json({error:"audio_base64 is required"},400);
      const id=crypto.randomUUID();let bytes;try{bytes=decodeBase64Audio(body.audio_base64)}catch(e){return json({error:e.message},400)}
      const mime=normalizeMimeType(body.mime_type,body.filename||"favorite.wav"),ext=mime==="audio/mpeg"?"mp3":mime==="audio/flac"?"flac":"wav",key="voice-profiles/favorites/"+id+"."+ext;
      await env.VOICE_BUCKET.put(key,bytes,{httpMetadata:{contentType:mime}});
      const indexKey="voice-profiles/favorites/index.json",existing=await env.VOICE_BUCKET.get(indexKey);
      let items=existing?((await existing.json()).items||[]):[];
      const item={id,key,mime_type:mime,title:String(body.title||"เสียงโปรด").slice(0,100),note:String(body.note||"").slice(0,500),created_at:new Date().toISOString(),size:bytes.byteLength};
      items.unshift(item);await env.VOICE_BUCKET.put(indexKey,JSON.stringify({version:1,items}),{httpMetadata:{contentType:"application/json; charset=utf-8"}});
      return json({item});
    }
    if(url.pathname.startsWith("/favorites/")&&request.method==="PUT"){
      const id=decodeURIComponent(url.pathname.slice(11));let body;try{body=await request.json()}catch{return json({error:"Invalid JSON"},400)}
      const key="voice-profiles/favorites/index.json",obj=await env.VOICE_BUCKET.get(key);if(!obj)return json({error:"Favorite not found"},404);
      const data=await obj.json(),item=(data.items||[]).find(x=>x.id===id);if(!item)return json({error:"Favorite not found"},404);
      if(body.title!==undefined)item.title=String(body.title).slice(0,100);if(body.note!==undefined)item.note=String(body.note).slice(0,500);
      await env.VOICE_BUCKET.put(key,JSON.stringify(data),{httpMetadata:{contentType:"application/json; charset=utf-8"}});return json({item});
    }
    if(url.pathname.startsWith("/favorites/")&&request.method==="GET"){
      const id=decodeURIComponent(url.pathname.slice(11)),obj=await env.VOICE_BUCKET.get("voice-profiles/favorites/index.json");if(!obj)return json({error:"Favorite not found"},404);
      const item=((await obj.json()).items||[]).find(x=>x.id===id);if(!item)return json({error:"Favorite not found"},404);
      const audio=await env.VOICE_BUCKET.get(item.key);if(!audio)return json({error:"Favorite audio missing"},404);
      return new Response(audio.body,{headers:{...CORS,"Content-Type":item.mime_type||"audio/wav","Content-Disposition":"inline"}});
    }
    if(url.pathname.startsWith("/favorites/")&&request.method==="DELETE"){
      const id=decodeURIComponent(url.pathname.slice(11)),key="voice-profiles/favorites/index.json",obj=await env.VOICE_BUCKET.get(key);if(!obj)return json({error:"Favorite not found"},404);
      const data=await obj.json(),items=data.items||[],item=items.find(x=>x.id===id);if(!item)return json({error:"Favorite not found"},404);
      await env.VOICE_BUCKET.delete(item.key);data.items=items.filter(x=>x.id!==id);await env.VOICE_BUCKET.put(key,JSON.stringify(data),{httpMetadata:{contentType:"application/json; charset=utf-8"}});return json({success:true,id});
    }
    if (url.pathname === "/presets" && request.method === "GET") {
      const obj=await env.VOICE_BUCKET.get("voice-profiles/favorites/presets.json");let items=[];
      if(obj){try{items=(await obj.json()).items||[]}catch{return json({error:"Preset index invalid"},500)}}
      return json({items});
    }
    if(url.pathname === "/presets" && request.method === "POST"){
      let body;try{body=await request.json()}catch{return json({error:"Invalid JSON"},400)}
      if(!body.settings||typeof body.settings!=="object")return json({error:"settings required"},400);
      const key="voice-profiles/favorites/presets.json",obj=await env.VOICE_BUCKET.get(key),data=obj?await obj.json():{version:1,items:[]};
      const item={id:crypto.randomUUID(),name:String(body.name||"การตั้งค่าโปรด").slice(0,80),note:String(body.note||"").slice(0,300),settings:body.settings,created_at:new Date().toISOString()};
      data.items=data.items||[];data.items.unshift(item);await env.VOICE_BUCKET.put(key,JSON.stringify(data),{httpMetadata:{contentType:"application/json; charset=utf-8"}});
      return json({item});
    }
    if(url.pathname.startsWith("/presets/")&&request.method==="PUT"){
      const id=decodeURIComponent(url.pathname.slice(9));let body;try{body=await request.json()}catch{return json({error:"Invalid JSON"},400)}
      const key="voice-profiles/favorites/presets.json",obj=await env.VOICE_BUCKET.get(key);if(!obj)return json({error:"Preset not found"},404);
      const data=await obj.json(),item=(data.items||[]).find(x=>x.id===id);if(!item)return json({error:"Preset not found"},404);
      if(body.name!==undefined)item.name=String(body.name).slice(0,80);if(body.note!==undefined)item.note=String(body.note).slice(0,300);if(body.settings!==undefined)item.settings=body.settings;
      await env.VOICE_BUCKET.put(key,JSON.stringify(data),{httpMetadata:{contentType:"application/json; charset=utf-8"}});return json({item});
    }
    if(url.pathname.startsWith("/presets/")&&request.method==="DELETE"){
      const id=decodeURIComponent(url.pathname.slice(9)),key="voice-profiles/favorites/presets.json",obj=await env.VOICE_BUCKET.get(key);if(!obj)return json({error:"Preset not found"},404);
      const data=await obj.json(),items=data.items||[];if(!items.some(x=>x.id===id))return json({error:"Preset not found"},404);
      data.items=items.filter(x=>x.id!==id);await env.VOICE_BUCKET.put(key,JSON.stringify(data),{httpMetadata:{contentType:"application/json; charset=utf-8"}});return json({success:true,id});
    }
    if (request.method === "OPTIONS") return new Response(null, { headers: CORS });
    if (request.method !== "POST") return json({ error: "POST JSON-RPC requests to this MCP endpoint" }, 405);

    let body;
    try {
      body = await request.json();
    } catch {
      return json({ error: "Invalid JSON" }, 400);
    }

    const id = body.id ?? null;
    const method = body.method;
    if (method === "initialize") {
      return rpc(id, {
        protocolVersion: body.params?.protocolVersion || "2025-03-26",
        capabilities: { tools: {} },
        serverInfo: { name: "voxcpm-chat-tts", version: "1.2.1" }
      });
    }
    if (method === "notifications/initialized" || method === "notifications/cancelled") {
      return new Response(null, { status: 202, headers: CORS });
    }
    if (method === "ping") return rpc(id, {});
    if (method === "tools/list") {
      return rpc(id, {
        tools: [{
          name: "generate_thai_speech",
          description: "Generate Thai speech using VoxCPM2. Supports voice design, reference-audio voice cloning, and high-fidelity cloning with the exact transcript of the reference audio.",
          inputSchema
        }]
      });
    }
    if (method === "tools/call") {
      const name = body.params?.name;
      const args = body.params?.arguments || {};
      if (name !== "generate_thai_speech") return err(id, -32602, "Unknown tool");
      if (typeof args.text !== "string" || !args.text.trim() || [...args.text].length > 1200) {
        return err(id, -32602, "text is required and must be 1–1200 characters");
      }
      if (args.clone_mode && !["design", "reference", "hifi"].includes(args.clone_mode)) {
        return err(id, -32602, "clone_mode must be design, reference, or hifi");
      }
      try {
        const output = await generateSpeech(args, env);
        return rpc(id, {
          content: [
            { type: "text", text: "VoxCPM2 generated speech successfully." },
            ...output.segments.map(segment => ({ type: "audio", data: segment.data, mimeType: segment.mimeType }))
          ],
          isError: false
        });
      } catch (error) {
        return rpc(id, {
          content: [{ type: "text", text: "VoxCPM2 generation failed: " + String(error?.message || error) }],
          isError: true
        });
      }
    }
    return err(id, -32601, "Method not found");
  }
};
