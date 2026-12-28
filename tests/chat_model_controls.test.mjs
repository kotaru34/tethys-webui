import test from 'node:test';
import assert from 'node:assert/strict';
import { approvedModelControlPicks, changeModelControlPick } from '../model_controls/chat_state.ts';

const model = (id, controls) => ({ id, info: { params: { model_controls: controls } } });
const control = (options, def) => ({ options: Object.fromEntries(options.map(k => [k, {label:k}])), default:def });
const catalog = [
	model('one', { depth: control(['cheap', 'deep'], 'cheap'), style: control(['plain','code'], 'plain') }),
	model('two', { depth: control(['brief','full'],'brief') })
];

test('new and legacy chats do not inherit another chat or global user picks', () => {
	const a = changeModelControlPick({}, 'one', 'depth', 'deep');
	const b = changeModelControlPick({}, 'one', 'style', 'code');
	assert.deepEqual(approvedModelControlPicks(a,catalog), {one:{depth:'deep'}});
	assert.deepEqual(approvedModelControlPicks(b,catalog), {one:{style:'code'}});
	assert.deepEqual(approvedModelControlPicks(undefined,catalog), {});
});
test('reset follows current model default without overwriting other models', () => {
	const raw = {one:{depth:'deep',style:'code'},two:{depth:'full'}};
	const next = changeModelControlPick(raw,'one','depth','');
	assert.deepEqual(next,{one:{style:'code'},two:{depth:'full'}});
	assert.equal(raw.one.depth,'deep');
	assert.deepEqual(changeModelControlPick({one:{depth:'deep'}},'one','depth',''),{});
});
test('model edits and removed controls are filtered; no fixed profile names', () => {
	const raw = {one:{depth:'deep',style:'code',removed:'foo'},two:{depth:'full'},gone:{x:'y'}};
	const changed = [model('one',{depth:control(['low-cost','fast'],'fast'),style:control(['code'],'code')})];
	assert.deepEqual(approvedModelControlPicks(raw,changed),{one:{style:'code'}});
	assert.deepEqual(approvedModelControlPicks({one:{depth:'low-cost'}},changed),{one:{depth:'low-cost'}});
});
test('malformed and prototype keys cannot create unapproved picks', () => {
	assert.deepEqual(approvedModelControlPicks({one:{depth:[],style:'constructor'}},catalog),{});
	assert.deepEqual(approvedModelControlPicks(['one'],catalog),{});
	const changed = changeModelControlPick({},'__proto__','__proto__','x');
	assert.equal(Object.getPrototypeOf(changed),Object.prototype);
	assert.equal(Object.hasOwn(changed,'__proto__'),true);
	assert.deepEqual(approvedModelControlPicks(changed,catalog),{});
});
