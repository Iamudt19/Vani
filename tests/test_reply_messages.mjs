import assert from 'node:assert/strict';
import {readFile} from 'node:fs/promises';
import {createRequire} from 'node:module';
import test from 'node:test';

const require=createRequire(new URL('../web/call/package.json',import.meta.url));
const ts=require('typescript');
const source=await readFile(new URL('../web/call/src/hooks/replyMessages.ts',import.meta.url),'utf8');
const js=ts.transpileModule(source,{compilerOptions:{target:ts.ScriptTarget.ES2022,module:ts.ModuleKind.ES2022}}).outputText;
const {requireAssistantReply,failedReplyMessage}=await import('data:text/javascript;base64,'+Buffer.from(js).toString('base64'));

test('Hindi and Kannada reply text is returned unchanged',()=>{
  for(const text of ['नमस्ते! मैं आपकी कैसे मदद करूँ?','ನಮಸ್ಕಾರ! ಹೇಗೆ ಸಹಾಯ ಮಾಡಲಿ?']){
    assert.equal(requireAssistantReply({reply:text}),text);
  }
});

test('empty or malformed replies are treated as failures',()=>{
  for(const result of [undefined,null,{}, {error:'unavailable'},{reply:null},{reply:7},{reply:''},{reply:'  '}]){
    assert.throws(()=>requireAssistantReply(result));
  }
});

test('failed Hindi and Kannada requests get a visible message in their language',()=>{
  assert.match(failedReplyMessage('hi',false),/जवाब/);
  assert.match(failedReplyMessage('kn',false),/ಉತ್ತರ/);
});

test('unknown booking outcomes ask for status checks rather than blind retries',()=>{
  assert.match(failedReplyMessage('hi',true),/स्थिति जाँचें/);
  assert.match(failedReplyMessage('kn',true),/ಸ್ಥಿತಿ ಪರಿಶೀಲಿಸಿ/);
  assert.match(failedReplyMessage('en',true),/Check booking or payment status/);
});
