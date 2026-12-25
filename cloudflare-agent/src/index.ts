async function dispatch(env, inputs = {}) {
  if (!env.GITHUB_TOKEN || !env.GITHUB_OWNER || !env.GITHUB_REPO || !env.GITHUB_WORKFLOW) throw new Error("GitHub Actions ยังตั้งค่าไม่ครบ");
  const started = new Date().toISOString();
  const workflow = inputs.workflow ? String(inputs.workflow) : (inputs.mode === "edit" ? "video-edit.yml" : env.GITHUB_WORKFLOW);
  const workflowInputs = {};
  if (inputs.mode === "edit") {
    for (const key of ["source_key", "project_id", "edit_id", "instruction", "tts_job_id", "tts_token"]) if (inputs[key]) workflowInputs[key] = String(inputs[key]);
    if (inputs.plan_json) workflowInputs.plan_json = typeof inputs.plan_json === "string" ? inputs.plan_json : JSON.stringify(inputs.plan_json);
  } else {
    for (const key of ["project_id", "tts_job_id", "tts_token", "variant", "style"]) if (inputs[key]) workflowInputs[key] = String(inputs[key]);
    for (const key of ["category", "queries", "publish", "topic_url", "topic_text"]) if (inputs[key] !== undefined && inputs[key] !== null && inputs[key] !== "") workflowInputs[key] = String(inputs[key]);
  }
  if (inputs.story_json) workflowInputs.story_json = JSON.stringify(inputs.story_json);
  if (inputs.script_json) workflowInputs.script_json = typeof inputs.script_json === "string" ? inputs.script_json : JSON.stringify(inputs.script_json);
  const url = "https://api.github.com/repos/" + env.GITHUB_OWNER + "/" + env.GITHUB_REPO + "/actions/workflows/" + workflow + "/dispatches";
  const response = await fetch(url, {method:"POST",headers:{"Authorization":"Bearer "+env.GITHUB_TOKEN,"Accept":"application/vnd.github+json","X-GitHub-Api-Version":"2022-11-28","Content-Type":"application/json","User-Agent":"Money-Love-Me-Studio"},body:JSON.stringify({ref:inputs.ref?String(inputs.ref):(env.GITHUB_REF||"main"),inputs:workflowInputs})});
  if (response.status !== 204) throw new Error("GitHub workflow dispatch failed ("+response.status+"): "+(await response.text()).slice(0,500));
  let run_id = null;
  for (let i=0;i<8&&!run_id;i++) {
    await new Promise(resolve=>setTimeout(resolve,1200));
    const q=await fetch("https://api.github.com/repos/"+env.GITHUB_OWNER+"/"+env.GITHUB_REPO+"/actions/workflows/"+workflow+"/runs?event=workflow_dispatch&per_page=5",{headers:{"Authorization":"Bearer "+env.GITHUB_TOKEN,"Accept":"application/vnd.github+json","User-Agent":"Money-Love-Me-Studio"}});
    if(q.ok){const d=await q.json();const found=(d.workflow_runs||[]).find(x=>x.created_at>=started);if(found)run_id=found.id;}
  }
  return {dispatched:true,workflow,ref:env.GITHUB_REF||"main",run_id};
}
export default {
 async fetch(request,env) {
  const url=new URL(request.url);
  if(url.pathname==="/health")return Response.json({ok:true,service:"Money Love Me Studio Cloud Scheduler",renderer:"GitHub Actions"});
  const studioToken=env.STUDIO_AGENT_TOKEN||env.CONTROL_TOKEN;
  if(!studioToken||request.headers.get("Authorization")!=="Bearer "+studioToken)return Response.json({error:"unauthorized"},{status:401});
  if(url.pathname==="/status"&&request.method==="GET"){
   const id=url.searchParams.get("run_id");let x;
   if(id){const r=await fetch("https://api.github.com/repos/"+env.GITHUB_OWNER+"/"+env.GITHUB_REPO+"/actions/runs/"+id,{headers:{"Authorization":"Bearer "+env.GITHUB_TOKEN,"Accept":"application/vnd.github+json","User-Agent":"Money-Love-Me-Studio"}});if(!r.ok)return Response.json({error:"github_status_failed",status:r.status},{status:502});x=await r.json();}
   else{const since=Number(url.searchParams.get("since")||0),workflow=url.searchParams.get("workflow")||env.GITHUB_WORKFLOW;const r=await fetch("https://api.github.com/repos/"+env.GITHUB_OWNER+"/"+env.GITHUB_REPO+"/actions/workflows/"+workflow+"/runs?event=workflow_dispatch&per_page=10",{headers:{"Authorization":"Bearer "+env.GITHUB_TOKEN,"Accept":"application/vnd.github+json","User-Agent":"Money-Love-Me-Studio"}});if(!r.ok)return Response.json({error:"github_status_failed",status:r.status},{status:502});const d=await r.json();x=(d.workflow_runs||[]).find(v=>Date.parse(v.created_at)>=since);}
   return Response.json({ok:true,run:x?{id:x.id,status:x.status,conclusion:x.conclusion,url:x.html_url,created_at:x.created_at}:null});
  }
  if(url.pathname==="/run"&&request.method==="POST"){try{const body=await request.json().catch(()=>({}));const result=await dispatch(env,body);return Response.json({ok:true,...result},{status:202});}catch(error){return Response.json({ok:false,error:error instanceof Error?error.message:"dispatch_failed"},{status:502});}}
  return new Response("Not found",{status:404});
 }
};