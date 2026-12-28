<script lang="ts">
	import { onMount } from 'svelte';
	import { WEBUI_API_BASE_URL } from '$lib/constants';
	import { getAllUsers } from '$lib/apis/users';
	import { toast } from 'svelte-sonner';
	import AdminSettingSection from './AdminSettingSection.svelte';
	import AdminSettingRow from './AdminSettingRow.svelte';
	import AdminSettingField from './AdminSettingField.svelte';
	import SettingsSelect from '$lib/components/common/SettingsSelect.svelte';

	type RetryConfig = {
		scope: string;
		user_ids: string[];
		force_after: number | undefined;
		force_mode: string;
		force_budget: number | undefined;
	};
	type RetryUser = { id: string; name: string; email?: string; role: string };

	let config: RetryConfig | null = null;
	let saved = '';
	let revision = '';
	let busy = false;
	let error = '';
	let users: RetryUser[] = [];
	let usersLoaded = false;
	let usersBusy = false;
	let usersError = '';
	let query = '';
	let page = 1;
	const pageSize = 12;
	const detachedForm = 'tethys-tool-retry-independent';
	const inputClass = 'w-full h-7 rounded-lg border border-base-100/50 bg-base-50/40 px-2 text-xs text-base-700 outline-hidden focus:border-blue-400 dark:border-base-0/[0.04] dark:bg-base-0/[0.03] dark:text-base-300';
	const buttonClass = 'rounded-lg px-3 py-1.5 text-xs border border-base-200 dark:border-base-700 disabled:opacity-40';
	$: dirty = config !== null && JSON.stringify(config) !== saved;
	$: valid = config !== null && Number.isInteger(config.force_after)
		&& (config.force_after ?? 0) >= 1 && (config.force_after ?? 0) <= 100
		&& Number.isInteger(config.force_budget) && (config.force_budget ?? 0) >= 1
		&& (config.force_budget ?? 0) <= 1000000;
	$: filtered = users.filter((u) =>
		(u.name + ' ' + (u.email ?? '') + ' ' + u.id).toLowerCase().includes(query.toLowerCase()));
	$: visible = filtered.slice((page - 1) * pageSize, page * pageSize);
	$: if (config?.scope === 'selected' && !usersLoaded && !usersBusy && !usersError) {
		loadUsers();
	}

	async function requestConfig(method = 'GET', body?: object) {
		const res = await fetch(`${WEBUI_API_BASE_URL}/configs/tethys/tool-retry`, {
			method,
			headers: { Authorization: `Bearer ${localStorage.token}`, 'Content-Type': 'application/json' },
			...(body ? { body: JSON.stringify(body) } : {})
		});
		const data = await res.json();
		if (!res.ok) throw new Error(typeof data.detail === 'string' ? data.detail : 'Retry settings request failed');
		return data;
	}

	function accept(data: { config: RetryConfig; revision: string }) {
		config = data.config;
		revision = data.revision;
		saved = JSON.stringify(config);
	}

	async function load() {
		if (busy) return;
		busy = true;
		error = '';
		try { accept(await requestConfig()); }
		catch (e) { error = e instanceof Error ? e.message : String(e); }
		finally { busy = false; }
	}

	async function save() {
		if (busy || !config || !valid || !dirty) return;
		busy = true;
		error = '';
		try {
			accept(await requestConfig('POST', { config, revision }));
			toast.success('Tool retry settings saved');
		} catch (e) {
			error = e instanceof Error ? e.message : String(e);
			toast.error(error);
		} finally { busy = false; }
	}

	async function loadUsers() {
		usersBusy = true;
		usersError = '';
		try {
			const data = await getAllUsers(localStorage.token);
			if (!Array.isArray(data?.users)) throw new Error('User list unavailable');
			users = data.users.filter((u: RetryUser) => u.role === 'user');
			usersLoaded = true;
		} catch (e) {
			usersError = e instanceof Error ? e.message : String(e);
		} finally { usersBusy = false; }
	}

	function toggleUser(id: string) {
		if (!config || busy) return;
		config = { ...config, user_ids: config.user_ids.includes(id)
			? config.user_ids.filter((x) => x !== id) : [...config.user_ids, id] };
	}

	function reset() {
		if (busy) return;
		config = { scope: 'admins', user_ids: [], force_after: 3, force_mode: 'original', force_budget: 2048 };
	}

	onMount(() => { load(); });
</script>

<AdminSettingSection title="Tool retry reasoning">
	<p class="text-xs text-base-500 dark:text-base-400">
		Temporarily disable thinking after failed native tool rounds on NInfer. A successful round restores the chat's selected mode.
	</p>
	{#if error}
		<p class="text-xs text-red-500" role="alert">{error}</p>
	{/if}
	{#if config}
		<AdminSettingRow label="Access" let:labelId>
			<SettingsSelect id={`${labelId}-control`} form={detachedForm} bind:value={config.scope} disabled={busy}>
				<option value="off">Disabled</option>
				<option value="admins">Administrators only</option>
				<option value="all">All regular users</option>
				<option value="selected">Administrators and selected users</option>
			</SettingsSelect>
		</AdminSettingRow>
		{#if config.scope === 'selected'}
			<AdminSettingField label="Selected users" forId="tethys-retry-search" description="Administrators always have access in this mode.">
				<div class="flex flex-col gap-2">
					{#if config.user_ids.length}
						<div class="flex flex-wrap gap-1">
							{#each config.user_ids as id (id)}
								<button type="button" class={buttonClass} disabled={busy} on:click={() => toggleUser(id)}
									aria-label={`Remove ${users.find((u) => u.id === id)?.name ?? id}`}>
									{users.find((u) => u.id === id)?.name ?? id} ×
								</button>
							{/each}
						</div>
					{/if}
					<input id="tethys-retry-search" form={detachedForm} class={inputClass} type="search" placeholder="Search users" bind:value={query} on:input={() => { page = 1; }} disabled={busy} />
					{#if usersBusy}
						<p class="text-xs text-base-500">Loading users…</p>
					{:else if usersError}
						<p class="text-xs text-red-500" role="alert">{usersError}</p>
						<button class={buttonClass} type="button" on:click={loadUsers}>Retry loading users</button>
					{:else if visible.length === 0}
						<p class="text-xs text-base-500">No matching users.</p>
					{:else}
						<div class="max-h-60 overflow-y-auto rounded-lg border border-base-200 dark:border-base-800 p-2">
							{#each visible as u (u.id)}
								<label class="flex items-center gap-2 py-1 text-xs">
									<input type="checkbox" form={detachedForm} checked={config.user_ids.includes(u.id)} on:change={() => toggleUser(u.id)} disabled={busy} />
									<span class="min-w-0 break-words">{u.name} <span class="text-base-500">{u.email ?? ''}</span></span>
								</label>
							{/each}
						</div>
						{#if filtered.length > pageSize}
							<div class="flex items-center justify-between text-xs">
								<button type="button" class={buttonClass} disabled={page === 1} on:click={() => page--}>Previous</button>
								<span>{page} / {Math.ceil(filtered.length / pageSize)}</span>
								<button type="button" class={buttonClass} disabled={page * pageSize >= filtered.length} on:click={() => page++}>Next</button>
							</div>
						{/if}
					{/if}
				</div>
			</AdminSettingField>
		{/if}
		{#if config.scope !== 'off'}
			<AdminSettingRow label="Force thinking after" description="Consecutive failed rounds, including the first failure. 1 = no fast retries." let:labelId>
				<input id={`${labelId}-control`} form={detachedForm} class="{inputClass} w-24!" type="number" min="1" max="100" step="1" bind:value={config.force_after} disabled={busy} />
			</AdminSettingRow>
			<AdminSettingRow label="Forced thinking mode" let:labelId>
				<SettingsSelect id={`${labelId}-control`} form={detachedForm} bind:value={config.force_mode} disabled={busy}>
					<option value="original">Original chat mode</option>
					<option value="low">Low (800 tokens)</option>
					<option value="medium">Medium (2,048 tokens)</option>
					<option value="high">High (40,960 tokens)</option>
					<option value="custom">Custom budget</option>
				</SettingsSelect>
			</AdminSettingRow>
			{#if config.force_mode === 'custom'}
				<AdminSettingRow label="Custom thinking budget" description="Tokens; capped by the existing completion limit." let:labelId>
					<input id={`${labelId}-control`} form={detachedForm} class="{inputClass} w-28!" type="number" min="1" max="1000000" step="1" bind:value={config.force_budget} disabled={busy} />
				</AdminSettingRow>
			{/if}
			{#if valid}
				<p class="text-xs text-base-500 dark:text-base-400">
					{(config.force_after ?? 1) - 1} fast retries before {config.force_mode === 'original' ? 'restoring the original mode' : 'forcing thinking'}.
				</p>
			{:else}
				<p class="text-xs text-red-500" role="alert">Enter a valid integer threshold and budget.</p>
			{/if}
		{/if}
		<div class="flex flex-wrap items-center justify-end gap-2 pt-2">
			{#if dirty}<span class="me-auto text-xs text-base-500">Unsaved retry settings</span>{/if}
			<button type="button" class={buttonClass} disabled={busy} on:click={reset}>Defaults</button>
			<button type="button" class={buttonClass} disabled={busy} on:click={load}>Reload</button>
			<button type="button" class="rounded-lg bg-base-900 px-3 py-1.5 text-xs text-white disabled:opacity-40 dark:bg-base-100 dark:text-base-900" disabled={busy || !dirty || !valid} on:click={save}>Save retry settings</button>
		</div>
	{:else}
		<button type="button" class={buttonClass} disabled={busy} on:click={load}>{busy ? 'Loading…' : 'Reload retry settings'}</button>
	{/if}
</AdminSettingSection>
