import test from 'node:test';
import assert from 'node:assert/strict';
import {projectPresentation,publicText,communityLabel} from '../community/communityPresentation.mjs';
test('structured outputs are a non-mutating allowlist',()=>{
    const source={done:true,content:'SECRET LEGACY',output:[
        {type:'reasoning',content:[{text:'SECRET THINK'}]},
        {type:'function_call',name:'search_web',arguments:'SECRET ARG'},
        {type:'function_call_output',output:[{text:'SECRET RESULT'}]},
        {type:'message',role:'assistant',content:[{type:'output_text',text:'final answer'}]},
        {type:'open_webui:context_compaction',summary:'SECRET SUMMARY'}
    ]};
    const before=JSON.stringify(source);const projected=projectPresentation(source);
    assert.equal(JSON.stringify(source),before);
    assert.equal(projected.output[0].content[0].text,'final answer');
    assert.doesNotMatch(JSON.stringify(projected),/SECRET/);
    assert.equal(projected.activity,'complete');
});
test('no legacy fallback when structured output is only reasoning',()=>{
    const result=projectPresentation({done:false,content:'private',output:[{type:'reasoning',content:[{text:'private'}]}]});
    assert.equal(result.content,'');assert.deepEqual(result.output,[]);assert.equal(result.activity,'thinking');
});
test('legacy nested and incomplete technical blocks',()=>{
    assert.equal(publicText('a<details type="reasoning">secret<details>nested</details></details>b'),'ab');
    assert.equal(publicText('a<think>secret'),'a');
    assert.equal(publicText('a<thi'),'a');
    assert.equal(publicText('a<details type="reasoning"'),'a');
    assert.equal(publicText('a<THINK>secret</THINK>b'),'ab');
    assert.equal(publicText('normal text'),'normal text');
});
test('generic labels never expose arbitrary tool names or arguments',()=>{
    assert.equal(projectPresentation({output:[{type:'function_call',name:'search_web',arguments:'secret'}]}).activity,'searching');
    assert.equal(projectPresentation({output:[{type:'function_call',name:'private-name'}]}).activity,'working');
    assert.equal(communityLabel('reading','uk-UA'),'Читаю вебсторінку…');
});
