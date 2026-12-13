// Presentation only. Never mutate the canonical history or use this as an ACL.
const TECH_TAG=/<\/?(?:details|think|analysis|reasoning|tool_calls)\b[^>]*>/gi;
export function publicText(value){
    const text=typeof value==='string'?value:'';
    let cursor=0,out='',stack=[];
    for(const match of text.matchAll(TECH_TAG)){
        if(!stack.length)out+=text.slice(cursor,match.index);
        const tag=/^<(\/?)([a-z_]+)/i.exec(match[0]);
        const name=tag[2].toLowerCase();
        if(tag[1]){
            if(stack.at(-1)===name)stack.pop();
        }else stack.push(name);
        cursor=match.index+match[0].length;
    }
    if(!stack.length)out+=text.slice(cursor);
    // Hide an incomplete opening tag during streaming.
    const last=out.lastIndexOf('<');
    if(last>=0 && /^<\/?[a-z_]*(?:\s+[^>]*)?$/i.test(out.slice(last))){
        const suffix=out.slice(last).replace(/^<\/?/,'').split(/\s/,1)[0].toLowerCase();
        if(['details','think','analysis','reasoning','tool_calls'].some(t=>t.startsWith(suffix)))out=out.slice(0,last);
    }
    return out;
}
const search=new Set(['search_web','web_search','tethys_search','quick_lookup','search_web_private']);
const fetchPage=new Set(['fetch_url','fetch_url_private','web_fetch']);
const memory=new Set(['memory_search','search_memory','memory_get','add_memory','update_memory','search_memories']);
export function projectPresentation(message){
    const raw=Array.isArray(message?.output)?message.output:[];
    const output=raw.flatMap(item=>{
        if(item?.type==='message' && (!item.role||item.role==='assistant')){
            return [{type:'message',role:'assistant',id:item.id,status:item.status,
                content:(Array.isArray(item.content)?item.content:[]).filter(p=>
                    ['output_text','text'].includes(p?.type)&&typeof p.text==='string'
                ).map(p=>({type:p.type,text:publicText(p.text)}))}];
        }
        if(item?.type==='image_generation_call'&&typeof item.result==='string'){
            return [{type:item.type,id:item.id,result:item.result,output_format:item.output_format}];
        }
        return [];
    });
    const text=raw.length?'':publicText(message?.content);
    const intermediate=raw.filter(item=>item&&item.type!=='message'&&item.type!=='image_generation_call');
    let activity='working';
    const current=intermediate.at(-1);
    if(message?.done)activity='complete';
    else if(current?.type==='tethys:progress'&&['working','thinking','searching','reading','memory'].includes(current.activity))activity=current.activity;
    else if(current?.type==='reasoning')activity='thinking';
    else if(current?.type==='web_search_call'||search.has(current?.name))activity='searching';
    else if(fetchPage.has(current?.name))activity='reading';
    else if(memory.has(current?.name))activity='memory';
    return {content:text,output,activity,showProgress:!message?.done||intermediate.length>0||text!==message?.content&&raw.length===0};
}
const labels={
    en:{working:'Working…',thinking:'Thinking…',searching:'Searching the web…',reading:'Reading a web page…',memory:'Checking memory…',complete:'Processed',error:'The response could not be completed. Please try again.'},
    uk:{working:'Опрацьовую…',thinking:'Думаю…',searching:'Шукаю інформацію…',reading:'Читаю вебсторінку…',memory:'Звертаюся до пам’яті…',complete:'Опрацьовано',error:'Не вдалося завершити відповідь. Спробуй ще раз.'}
};
export function communityLabel(key,language){
    return labels[typeof language==='string'&&language.toLowerCase().startsWith('uk')?'uk':'en'][key]??labels.en.working;
}
