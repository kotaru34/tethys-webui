"""Build-time UI overlay for the exact upstream v0.14.0. No live container patching."""
import argparse, hashlib, shutil
from pathlib import Path
ROOT=Path(__file__).parent
TARGET=Path("src/lib/components/chat/Messages/ResponseMessage.svelte")
EXPECTED="48453ba9c4d81da56936a783b953632059130b81"
def blob(data):
    return hashlib.sha1(f"blob {len(data)}\0".encode()+data).hexdigest()
def replace(s,a,b):
    if s.count(a)!=1: raise ValueError("unexpected source anchor: "+a[:120])
    return s.replace(a,b,1)
def transform(raw):
    if blob(raw)!=EXPECTED: raise ValueError("unsupported ResponseMessage.svelte")
    s=raw.decode()
    s=replace(s,"import ContentRenderer from './ContentRenderer.svelte';","import ContentRenderer from './ContentRenderer.svelte';\n\timport { projectPresentation, communityLabel } from './communityPresentation.mjs';")
    s=replace(s,"$: statusEntries = message?.statusHistory", "$: communityView = $user?.role !== 'admin';\n\t$: publicView = projectPresentation(message);\n\t$: statusEntries = message?.statusHistory")
    s=replace(s,"$: visibleResponseContent =\n\t\tgetOutputText(message.output) || removeAllDetails(message.content ?? '');","$: visibleResponseContent = communityView\n\t\t? (getOutputText(publicView.output) || publicView.content)\n\t\t: (getOutputText(message.output) || removeAllDetails(message.content ?? ''));")
    s=replace(s,"{#if showSelectedModel}","{#if showSelectedModel && !communityView}")
    s=replace(s,"{#if message.contextSummary}","{#if message.contextSummary && !communityView}")
    s=replace(s,"{#if model?.info?.meta?.capabilities?.status_updates ?? true}\n\t\t\t\t\t\t\t<StatusHistory statusHistory={message?.statusHistory} />\n\t\t\t\t\t\t{/if}","{#if communityView}\n\t\t\t\t\t\t\t{#if publicView.showProgress && !message.error}<div class=\"my-2 text-xs text-base-500\" role=\"status\">{communityLabel(publicView.activity, $i18n.language)}</div>{/if}\n\t\t\t\t\t\t{:else if model?.info?.meta?.capabilities?.status_updates ?? true}\n\t\t\t\t\t\t\t<StatusHistory statusHistory={message?.statusHistory} />\n\t\t\t\t\t\t{/if}")
    s=replace(s,"{#if !readOnly && message?.embeds && message.embeds.length > 0}","{#if !communityView && !readOnly && message?.embeds && message.embeds.length > 0}")
    s=replace(s,"{#if edit === true}","{#if edit === true && !communityView}")
    s=replace(s,"content={message.content ?? ''}\n\t\t\t\t\t\t\t\t\toutput={message.output}","content={communityView ? publicView.content : (message.content ?? '')}\n\t\t\t\t\t\t\t\t\toutput={communityView ? publicView.output : message.output}")
    s=replace(s,"allowEmbeds={!readOnly}","allowEmbeds={!communityView && !readOnly}")
    s=replace(s,"allowToolApproval={allowToolApproval &&","allowToolApproval={!communityView && allowToolApproval &&")
    s=replace(s,"<Error content={message?.error?.content ?? message.content} />","<Error content={communityView ? communityLabel('error', $i18n.language) : (message?.error?.content ?? message.content)} />")
    s=replace(s,"{#if message.code_executions}","{#if message.code_executions && !communityView}")
    s=replace(s,"{#if $user?.role === 'user' ? ($user?.permissions?.chat?.edit ?? true) : true}","{#if !communityView && ($user?.role === 'user' ? ($user?.permissions?.chat?.edit ?? true) : true)}")
    s=replace(s,"{#if Object.keys(message.usage ?? {}).some((key) => key !== 'incomplete') && $visibleControls['chat.usage']}","{#if !communityView && Object.keys(message.usage ?? {}).some((key) => key !== 'incomplete') && $visibleControls['chat.usage']}")
    return s
def patch(checkout,out):
    content=transform((checkout/TARGET).read_bytes())
    if out.exists():raise ValueError("output must not exist")
    dst=out/TARGET;dst.parent.mkdir(parents=True)
    dst.write_text(content)
    shutil.copyfile(ROOT/"community/communityPresentation.mjs",dst.parent/"communityPresentation.mjs")
if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__);p.add_argument("checkout",type=Path);p.add_argument("output",type=Path)
    a=p.parse_args();patch(a.checkout,a.output)
