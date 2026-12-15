<script>
	import { onMount } from 'svelte';
	import {
		getStores,
		addStore,
		patchStore,
		deleteStore,
		syncStore,
		syncAllStores,
		getStoreLogs,
		searchProducts,
		getStoreTypes,
		detectStore,
		addStoreUrl,
		patchStoreUrl,
		deleteStoreUrl,
		getOrphanListings,
		cleanupOrphanListings
	} from '$lib/api.js';
	import { Check, ExternalLink, Search, TriangleAlert, Trash2 } from '@lucide/svelte';
	import { watchlist as watchStore } from '$lib/watchlist.svelte.js';
	import { storeColors } from '$lib/storeColors.svelte.js';
	import { toast } from '$lib/toast.svelte.js';
	import { fmtDate, fmtRelative } from '$lib/dateFormat.svelte.js';
	import { syncRunUrl, ORPHANS_URL } from '$lib/browse.js';
	import * as Card from '$lib/components/ui/card';
	import { Badge } from '$lib/components/ui/badge';
	import { Button } from '$lib/components/ui/button';
	import { Input } from '$lib/components/ui/input';
	import JsonApiMapping from '$lib/components/JsonApiMapping.svelte';

	let stores = $state([]);
	let loading = $state(true);
	let syncing = $state({});
	let syncingAll = $state(false);
	let syncResults = $state({});
	let warningOpen = $state({});
	let syncAllResults = $state(null);
	let addError = $state('');
	let logsOpen = $state({});
	let logsData = $state({});
	let logsLoading = $state({});
	// store_id → whether the confirm panel's "delete its listings" box is ticked
	let removing = $state({});
	let orphans = $state(null);
	let cleaning = $state(false);

	// add store form — URL first, everything else derived from what we detect
	const PLATFORM_LABELS = {
		shopify: 'Shopify',
		woocommerce: 'WooCommerce',
		wix: 'Wix',
		opencart: 'OpenCart',
		json_api: 'JSON API'
	};
	const DEFAULT_SYNC_HOURS = 4;
	const DEFAULT_SCRAPE_CONFIG = {
		timeout_sec: 30,
		request_delay_sec: 2,
		sync_interval_hours: DEFAULT_SYNC_HOURS
	};
	const DEFAULT_RATE_LIMIT_RETRIES = 2;
	let storeTypes = $state([
		{ type: 'shopify', default_collection_path: '/collections/board-games' }
	]);
	let urlInput = $state('');
	let urlError = $state('');
	let detecting = $state(false);
	let detected = $state(null);
	let jsonApiConfig = $state(null);
	let adding = $state(false);
	// 'existing' attaches the pasted URL to a store already configured.
	let addMode = $state('new');
	let targetStoreId = $state('');
	let newStore = $state({
		id: '',
		name: '',
		type: 'shopify',
		base_url: '',
		collection_path: '/collections/board-games'
	});

	const targetStore = $derived(stores.find((s) => s.id === targetStoreId) ?? null);
	const targetHasPath = $derived(
		(targetStore?.urls ?? []).some(
			(u) => u.collection_path === normalizePath(newStore.collection_path)
		)
	);

	function defaultPathFor(type) {
		return storeTypes.find((t) => t.type === type)?.default_collection_path ?? '/';
	}

	/** Matches the server: leading slash kept, trailing one dropped. */
	function normalizePath(raw) {
		const v = (raw ?? '').trim();
		if (!v) return '/';
		return v.replace(/\/+$/, '') || '/';
	}

	function normalizeUrl(raw) {
		const trimmed = raw.trim();
		if (!trimmed) return null;
		const withScheme = /^https?:\/\//i.test(trimmed) ? trimmed : `https://${trimmed}`;
		try {
			return new URL(withScheme);
		} catch {
			return null;
		}
	}

	async function runDetect() {
		const url = normalizeUrl(urlInput);
		if (!url || !url.hostname.includes('.')) {
			urlError = 'Enter a full shop URL, e.g. https://example-shop.com';
			return;
		}
		urlError = '';
		addError = '';
		detecting = true;
		try {
			// The server splits the shop URL from the pasted category path.
			const result = await detectStore(url.href);
			detected = result;
			jsonApiConfig = result.json_api?.config ?? null;
			const type = result.type ?? newStore.type;
			newStore = {
				id: '',
				name: '',
				type,
				base_url: result.base_url,
				collection_path: result.collection_path || defaultPathFor(type)
			};
			// A shop already being tracked gets the URL added to it by default.
			addMode = result.matches?.length ? 'existing' : 'new';
			targetStoreId = result.matches?.[0] ?? stores[0]?.id ?? '';
		} catch (e) {
			urlError = e.message;
			detected = null;
		} finally {
			detecting = false;
		}
	}

	function resetAdd() {
		detected = null;
		jsonApiConfig = null;
		urlInput = '';
		urlError = '';
		addError = '';
		addMode = 'new';
	}

	// scrape config editing — keyed by store id
	let editingConfig = $state({}); // store_id → { timeout_sec, request_delay_sec, sync_interval_hours }
	let savingConfig = $state({});

	// basic field editing — keyed by store id
	let editingBasic = $state({}); // store_id → { name, base_url }
	let savingBasic = $state({});

	// listing URLs — keyed by store id; a string means the add row is open
	let addingUrl = $state({});
	let savingUrl = $state({});

	// product search
	let selectedStore = $state('');
	let productQuery = $state('');
	let products = $state([]);
	let productSearching = $state(false);

	async function load() {
		stores = await getStores();
		loading = false;
		try {
			storeTypes = await getStoreTypes();
		} catch {
			// Keep the built-in default list; the form still works.
		}
		await loadOrphans();
	}

	async function loadOrphans() {
		try {
			orphans = await getOrphanListings();
		} catch {
			orphans = null;
		}
	}

	function parseCfg(store) {
		try {
			return JSON.parse(store.scrape_config);
		} catch {
			return {};
		}
	}

	function startEditCfg(store) {
		editingConfig[store.id] = { ...parseCfg(store) };
	}

	function cancelEditCfg(id) {
		delete editingConfig[id];
		editingConfig = { ...editingConfig };
	}

	function startEditBasic(store) {
		editingBasic[store.id] = { name: store.name, base_url: store.base_url };
	}

	function cancelEditBasic(id) {
		delete editingBasic[id];
		editingBasic = { ...editingBasic };
	}

	async function saveBasic(store) {
		savingBasic[store.id] = true;
		try {
			await patchStore(store.id, {
				name: editingBasic[store.id].name,
				base_url: editingBasic[store.id].base_url
			});
			await load();
			cancelEditBasic(store.id);
		} finally {
			savingBasic[store.id] = false;
		}
	}

	/** @param {string|null} hex null restores the colour derived from the store id */
	async function saveColor(store, hex) {
		storeColors.set(store.id, hex); // paint now; the reload only confirms
		try {
			await patchStore(store.id, { color: hex });
			await load();
		} catch (e) {
			storeColors.set(store.id, store.color ?? null);
			toast.error(e.message);
		}
	}

	async function saveCfg(store) {
		savingConfig[store.id] = true;
		try {
			await patchStore(store.id, { scrape_config: JSON.stringify(editingConfig[store.id]) });
			await load();
			cancelEditCfg(store.id);
		} finally {
			savingConfig[store.id] = false;
		}
	}

	async function submitAdd() {
		addError = '';
		const path = newStore.collection_path.trim();
		if (path && !path.startsWith('/')) {
			addError = 'Category path must start with /';
			return;
		}
		const jsonApi = newStore.type === 'json_api';
		if (jsonApi && !jsonApiConfig?.endpoint) {
			addError = 'Find the product API first';
			return;
		}
		adding = true;
		try {
			// Blank name/id are filled in from the URL server-side.
			await addStore({
				...newStore,
				id: newStore.id.trim(),
				name: newStore.name.trim(),
				collection_path: path || '/',
				...(jsonApi && {
					scrape_config: JSON.stringify({ ...DEFAULT_SCRAPE_CONFIG, json_api: jsonApiConfig })
				})
			});
			resetAdd();
			await load();
		} catch (e) {
			addError = e.message;
		} finally {
			adding = false;
		}
	}

	async function attachUrl() {
		addError = '';
		const path = newStore.collection_path.trim();
		if (path && !path.startsWith('/')) {
			addError = 'Category path must start with /';
			return;
		}
		if (!targetStoreId) {
			addError = 'Pick a store to add this URL to';
			return;
		}
		adding = true;
		try {
			await addStoreUrl(targetStoreId, { collection_path: path || '/' });
			resetAdd();
			await load();
		} catch (e) {
			addError = e.message;
		} finally {
			adding = false;
		}
	}

	function startAddUrl(store) {
		addingUrl[store.id] = '';
	}

	function cancelAddUrl(id) {
		delete addingUrl[id];
		addingUrl = { ...addingUrl };
	}

	async function saveUrl(store) {
		savingUrl[store.id] = true;
		try {
			await addStoreUrl(store.id, { collection_path: addingUrl[store.id].trim() || '/' });
			cancelAddUrl(store.id);
			await load();
		} catch (e) {
			toast.error(e.message);
		} finally {
			savingUrl[store.id] = false;
		}
	}

	async function toggleUrl(store, url) {
		try {
			await patchStoreUrl(store.id, url.id, { enabled: !url.enabled });
			await load();
		} catch (e) {
			toast.error(e.message);
		}
	}

	async function removeUrl(store, url) {
		if (!confirm(`Stop syncing ${url.collection_path} for "${store.name}"?`)) return;
		try {
			await deleteStoreUrl(store.id, url.id);
			await load();
		} catch (e) {
			toast.error(e.message);
		}
	}

	async function sync(storeId, urlId = null) {
		const key = urlId == null ? storeId : `${storeId}:${urlId}`;
		syncing[key] = true;
		syncResults[storeId] = null;
		try {
			syncResults[storeId] = await syncStore(storeId, urlId);
		} catch {
			// A failed sync is recorded on the store, which the reload below shows.
		}
		try {
			await load();
			if (logsOpen[storeId]) await loadLogs(storeId);
		} finally {
			syncing[key] = false;
		}
	}

	async function syncAll() {
		syncingAll = true;
		syncAllResults = null;
		try {
			const results = await syncAllStores();
			syncAllResults = results;
			await load();
		} finally {
			syncingAll = false;
		}
	}

	function startRemove(store) {
		// Listings are kept by default — a store re-added later picks them back up.
		removing[store.id] = false;
	}

	function cancelRemove(id) {
		delete removing[id];
		removing = { ...removing };
	}

	async function confirmRemove(store) {
		const purge = removing[store.id];
		try {
			const result = await deleteStore(store.id, purge);
			cancelRemove(store.id);
			await load();
			toast.success(
				result.deleted_listings
					? `Removed ${store.name} and ${listingWord(result.deleted_listings)}`
					: `Removed ${store.name}`
			);
		} catch (e) {
			toast.error(e.message);
		}
	}

	async function cleanupOrphans() {
		cleaning = true;
		try {
			const { deleted } = await cleanupOrphanListings();
			await load();
			toast.success(`Deleted ${listingWord(deleted)}`);
		} catch (e) {
			toast.error(e.message);
		} finally {
			cleaning = false;
		}
	}

	function listingWord(n) {
		return `${n} listing${n === 1 ? '' : 's'}`;
	}

	async function toggleLogs(storeId) {
		if (logsOpen[storeId]) {
			logsOpen[storeId] = false;
			return;
		}
		logsOpen[storeId] = true;
		await loadLogs(storeId);
	}

	async function loadLogs(storeId) {
		logsLoading[storeId] = true;
		try {
			logsData[storeId] = await getStoreLogs(storeId);
		} finally {
			logsLoading[storeId] = false;
		}
	}

	async function searchStore() {
		if (!selectedStore || !productQuery.trim()) return;
		productSearching = true;
		try {
			products = await searchProducts(selectedStore, productQuery);
		} finally {
			productSearching = false;
		}
	}

	function watch(product) {
		// Shared store handles add/remove + toast and keeps the button in sync.
		return watchStore.toggle({ product });
	}

	/** A category page a sync walks — base URL joined with one listing path. */
	function listingUrl(store, path) {
		try {
			return new URL(path || '/', store.base_url).href;
		} catch {
			return store.base_url;
		}
	}

	function hostOf(url) {
		try {
			return new URL(url).hostname.replace(/^www\./, '');
		} catch {
			return url;
		}
	}

	function fmtDuration(startIso, endIso) {
		if (!startIso || !endIso) return '';
		const ms = new Date(endIso) - new Date(startIso);
		return ms < 1000 ? `${ms}ms` : `${(ms / 1000).toFixed(1)}s`;
	}

	onMount(load);
</script>

<div class="space-y-6">
	<div class="flex items-center justify-between">
		<h1 class="text-2xl font-bold">Stores</h1>
		{#if stores.length > 0}
			<Button variant="outline" onclick={syncAll} disabled={syncingAll}>
				{syncingAll ? 'Syncing all…' : 'Sync all stores'}
			</Button>
		{/if}
	</div>

	{#if syncAllResults}
		<Card.Root>
			<Card.Content class="space-y-1 pt-4">
				{#each syncAllResults as r}
					<div class="flex items-center gap-2 text-sm">
						<span class="font-medium">{r.store_id}</span>
						{#if r.result.error}
							<span class="text-destructive">✗ {r.result.error}</span>
						{:else}
							<span class="text-green-600">
								✓ +{r.result.new_products} new, {r.result.price_changes} price changes
							</span>
						{/if}
					</div>
				{/each}
			</Card.Content>
		</Card.Root>
	{/if}

	<!-- Listings whose store is gone -->
	{#if orphans && orphans.listings > 0}
		<Card.Root class="border-amber-500/40 bg-amber-500/5">
			<Card.Content class="space-y-3 pt-4">
				<div class="flex items-start gap-2">
					<TriangleAlert class="mt-0.5 size-4 shrink-0 text-amber-600" />
					<div class="space-y-1">
						<p class="text-sm font-medium">
							{listingWord(orphans.listings)} left over from removed stores
						</p>
						<p class="text-xs text-muted-foreground">
							From {orphans.stores.map((s) => s.store_id).join(', ')}. They still show up
							everywhere, and no sync will ever price them again.
						</p>
					</div>
				</div>
				<div class="flex flex-wrap items-center gap-2">
					<Button size="sm" variant="outline" href={ORPHANS_URL}>Show them in Browse</Button>
					<Button size="sm" variant="destructive" onclick={cleanupOrphans} disabled={cleaning}>
						<Trash2 class="size-3.5" />
						{cleaning ? 'Cleaning up…' : `Delete ${listingWord(orphans.listings)}`}
					</Button>
				</div>
			</Card.Content>
		</Card.Root>
	{/if}

	<!-- Current stores -->
	{#if !loading && stores.length > 0}
		<div class="space-y-3">
			<h2 class="text-sm font-medium text-muted-foreground">Configured stores</h2>
			{#each stores as store}
				{@const cfg = parseCfg(store)}
				{@const warning = storeTypes.find((t) => t.type === store.type)?.warning}
				<Card.Root class="px-4 py-3">
					<div class="space-y-3">
						<div class="flex flex-wrap items-start justify-between gap-x-4 gap-y-2">
							<div class="flex min-w-0 items-center gap-2">
								<label
									class="relative size-5 shrink-0 cursor-pointer rounded-full ring-1 ring-border"
									style="background:{storeColors.of(store.id)}"
									title="Accent colour for {store.name}"
								>
									<input
										type="color"
										value={storeColors.of(store.id)}
										onchange={(e) => saveColor(store, e.currentTarget.value)}
										class="absolute inset-0 cursor-pointer opacity-0"
									/>
								</label>
								<div class="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1">
									{#if editingBasic[store.id]}
										<Input bind:value={editingBasic[store.id].name} class="h-7 w-44 text-sm" />
									{:else}
										<span class="truncate font-medium">{store.name}</span>
									{/if}
									<Badge variant="outline" class="text-xs">{store.type}</Badge>
									{#if warning}
										<button
											type="button"
											aria-label={warning.title}
											aria-expanded={!!warningOpen[store.id]}
											title={warning.title}
											onclick={() => (warningOpen[store.id] = !warningOpen[store.id])}
											class="text-amber-600 hover:text-amber-700"
										>
											<TriangleAlert class="size-4" />
										</button>
									{/if}
									{#if !store.enabled}
										<Badge variant="secondary" class="text-xs">disabled</Badge>
									{/if}
									{#if store.color}
										<button
											onclick={() => saveColor(store, null)}
											class="text-[0.65rem] text-muted-foreground hover:text-foreground"
										>
											reset colour
										</button>
									{/if}
								</div>
							</div>

							<div class="text-xs">
								{#if store.rate_limited}
									<div class="flex items-center gap-1 font-medium text-amber-600">
										<TriangleAlert class="size-3.5 shrink-0" />
										Rate limited
									</div>
									<div class="max-w-xs break-words text-muted-foreground">
										{store.last_sync_error}. This shop is refusing this app, so syncing again won't
										help until it lifts.
									</div>
								{:else if store.last_sync_error}
									<div class="font-medium text-destructive">✗ Sync failed</div>
									<div class="max-w-xs break-words text-muted-foreground">
										{store.last_sync_error}
									</div>
								{:else if store.last_synced_at}
									<div class="text-green-600">✓ Synced {fmtRelative(store.last_synced_at)}</div>
									<div class="text-muted-foreground">{fmtDate(store.last_synced_at)}</div>
								{:else}
									<span class="text-muted-foreground">Never synced</span>
								{/if}
							</div>
						</div>

						{#if warning && warningOpen[store.id]}
							<div
								class="space-y-1 rounded-md border border-amber-500/40 bg-amber-500/5 p-3 text-xs"
							>
								<p class="font-medium text-amber-600">
									{warning.title} (first on {fmtDate(warning.since)})
								</p>
								<ul class="list-disc space-y-0.5 pl-4 text-muted-foreground">
									{#each warning.tips as tip}
										<li>{tip}</li>
									{/each}
								</ul>
							</div>
						{/if}

						{#if editingBasic[store.id]}
							<label class="block space-y-1">
								<span class="text-xs text-muted-foreground">Shop URL</span>
								<Input bind:value={editingBasic[store.id].base_url} class="h-8 text-xs" />
							</label>
						{:else}
							<a
								href={store.base_url}
								target="_blank"
								class="inline-flex items-center gap-1 text-sm text-muted-foreground hover:text-foreground hover:underline"
							>
								<ExternalLink class="size-3.5 shrink-0" />
								{hostOf(store.base_url)}
							</a>
						{/if}

						<div class="space-y-1">
							{#each store.urls ?? [] as u}
								<div class="flex flex-wrap items-center gap-x-3 gap-y-1 text-sm">
									<a
										href={listingUrl(store, u.collection_path)}
										target="_blank"
										title="Open the category page this store syncs"
										class="inline-flex min-w-0 items-center gap-1 {u.enabled
											? 'text-muted-foreground'
											: 'text-muted-foreground/60 line-through'} hover:text-foreground hover:underline"
									>
										<ExternalLink class="size-3.5 shrink-0" />
										<span class="truncate">{u.collection_path}</span>
									</a>
									{#if u.label}
										<span class="text-xs text-muted-foreground">{u.label}</span>
									{/if}
									<button
										onclick={() => toggleUrl(store, u)}
										aria-label="{u.enabled
											? 'Pause'
											: 'Resume'} scheduled syncing {u.collection_path}"
										title="Paused URLs skip scheduled syncs; Sync now still fetches them"
										class="text-xs text-muted-foreground hover:text-foreground hover:underline"
									>
										{u.enabled ? 'Pause' : 'Resume'}
									</button>
									<button
										onclick={() => sync(store.id, u.id)}
										disabled={syncing[store.id] || syncing[`${store.id}:${u.id}`]}
										aria-label="Sync only {u.collection_path}"
										class="text-xs text-muted-foreground hover:text-foreground hover:underline disabled:opacity-50"
									>
										{syncing[`${store.id}:${u.id}`] ? 'Syncing…' : 'Sync'}
									</button>
									<button
										onclick={() => removeUrl(store, u)}
										aria-label="Remove {u.collection_path}"
										class="text-xs text-muted-foreground hover:text-destructive hover:underline"
									>
										Remove
									</button>
								</div>
							{/each}

							{#if addingUrl[store.id] !== undefined}
								<div class="flex flex-wrap items-center gap-2 pt-1">
									<Input
										bind:value={addingUrl[store.id]}
										placeholder={defaultPathFor(store.type)}
										aria-label="New category path for {store.name}"
										onkeydown={(e) => e.key === 'Enter' && saveUrl(store)}
										class="h-7 max-w-xs text-xs"
									/>
									<Button
										size="sm"
										onclick={() => saveUrl(store)}
										disabled={savingUrl[store.id]}
										class="h-7 text-xs"
									>
										{savingUrl[store.id] ? 'Adding…' : 'Add'}
									</Button>
									<Button
										size="sm"
										variant="ghost"
										onclick={() => cancelAddUrl(store.id)}
										class="h-7 text-xs"
									>
										Cancel
									</Button>
								</div>
							{:else}
								<button
									onclick={() => startAddUrl(store)}
									class="text-xs text-muted-foreground hover:text-foreground hover:underline"
								>
									+ Add category URL
								</button>
							{/if}
						</div>

						{#if editingConfig[store.id]}
							<div class="space-y-2 rounded-md border p-3">
								<div class="grid gap-2 sm:grid-cols-3">
									<label class="space-y-1">
										<span class="text-xs text-muted-foreground">Timeout (s)</span>
										<Input
											type="number"
											bind:value={editingConfig[store.id].timeout_sec}
											class="h-8 text-xs"
										/>
									</label>
									<label class="space-y-1">
										<span class="text-xs text-muted-foreground">Page delay (s)</span>
										<Input
											type="number"
											step="0.1"
											bind:value={editingConfig[store.id].request_delay_sec}
											class="h-8 text-xs"
										/>
									</label>
									<label class="space-y-1">
										<span class="text-xs text-muted-foreground">Sync every (h)</span>
										<Input
											type="number"
											bind:value={editingConfig[store.id].sync_interval_hours}
											class="h-8 text-xs"
										/>
									</label>
									{#if store.type === 'shopify'}
										<label class="space-y-1">
											<span class="text-xs text-muted-foreground">Retries when rate limited</span>
											<Input
												type="number"
												min="0"
												max="10"
												placeholder={String(DEFAULT_RATE_LIMIT_RETRIES)}
												bind:value={editingConfig[store.id].rate_limit_retries}
												class="h-8 text-xs"
											/>
										</label>
									{/if}
								</div>
								{#if store.type === 'json_api'}
									<JsonApiMapping
										baseUrl={store.base_url}
										collectionPath={store.urls[0]?.collection_path}
										bind:config={editingConfig[store.id].json_api}
									/>
								{/if}
								<div class="flex gap-2">
									<Button
										size="sm"
										onclick={() => saveCfg(store)}
										disabled={savingConfig[store.id]}
										class="h-7 text-xs"
									>
										{savingConfig[store.id] ? 'Saving…' : 'Save'}
									</Button>
									<Button
										size="sm"
										variant="ghost"
										onclick={() => cancelEditCfg(store.id)}
										class="h-7 text-xs"
									>
										Cancel
									</Button>
								</div>
							</div>
						{:else}
							<div
								class="flex flex-wrap items-center gap-x-4 gap-y-1 text-xs text-muted-foreground"
							>
								<span>Timeout {cfg.timeout_sec ?? 30}s</span>
								<span>Page delay {cfg.request_delay_sec ?? 1}s</span>
								<span>Sync every {cfg.sync_interval_hours ?? DEFAULT_SYNC_HOURS}h</span>
								{#if store.type === 'shopify'}
									<span>Retries {cfg.rate_limit_retries ?? DEFAULT_RATE_LIMIT_RETRIES}</span>
								{/if}
								<button
									onclick={() => startEditCfg(store)}
									class="hover:text-foreground hover:underline"
								>
									Edit
								</button>
							</div>
						{/if}

						<div class="flex flex-wrap items-center gap-2 border-t pt-3">
							<Button
								size="sm"
								variant="outline"
								onclick={() => sync(store.id)}
								disabled={syncing[store.id]}
							>
								{syncing[store.id] ? 'Syncing…' : 'Sync now'}
							</Button>
							<Button size="sm" variant="ghost" onclick={() => toggleLogs(store.id)}>
								{logsOpen[store.id] ? 'Hide logs' : 'Logs'}
							</Button>
							{#if editingBasic[store.id]}
								<Button size="sm" onclick={() => saveBasic(store)} disabled={savingBasic[store.id]}>
									{savingBasic[store.id] ? 'Saving…' : 'Save'}
								</Button>
								<Button size="sm" variant="ghost" onclick={() => cancelEditBasic(store.id)}>
									Cancel
								</Button>
							{:else}
								<Button size="sm" variant="ghost" onclick={() => startEditBasic(store)}>
									Edit details
								</Button>
							{/if}
							<Button
								size="sm"
								variant="destructive"
								onclick={() => startRemove(store)}
								disabled={removing[store.id] !== undefined}
								class="ml-auto"
							>
								Remove
							</Button>
						</div>

						{#if removing[store.id] !== undefined}
							<div class="space-y-2 rounded-md border border-destructive/40 p-3">
								<p class="text-sm font-medium">Remove "{store.name}"?</p>
								{#if store.listing_count > 0}
									<label class="flex items-start gap-2 text-sm">
										<input type="checkbox" bind:checked={removing[store.id]} class="mt-1" />
										<span>
											Also delete its {listingWord(store.listing_count)}
											<span class="block text-xs text-muted-foreground">
												Left in place, they stay in the catalog with no shop behind them — you can
												clean them up later.
											</span>
										</span>
									</label>
								{:else}
									<p class="text-xs text-muted-foreground">It has no listings to delete.</p>
								{/if}
								<div class="flex flex-wrap gap-2">
									<Button size="sm" variant="destructive" onclick={() => confirmRemove(store)}>
										{removing[store.id] ? 'Remove store and listings' : 'Remove store'}
									</Button>
									<Button size="sm" variant="ghost" onclick={() => cancelRemove(store.id)}>
										Cancel
									</Button>
								</div>
							</div>
						{/if}

						{#if syncResults[store.id]}
							<p class="text-xs text-muted-foreground">
								+{syncResults[store.id].new_products} new, {syncResults[store.id].price_changes} price
								changes
							</p>
						{/if}

						{#if logsOpen[store.id]}
							{#if logsLoading[store.id]}
								<span class="text-xs text-muted-foreground">Loading logs…</span>
							{:else if logsData[store.id]?.length === 0}
								<span class="text-xs text-muted-foreground">No sync history yet.</span>
							{:else if logsData[store.id]}
								<div class="max-h-48 divide-y overflow-y-auto rounded-md border text-xs">
									{#each logsData[store.id] as log}
										<div class="flex items-start gap-2 px-2 py-1.5">
											<span class="shrink-0 {log.error ? 'text-destructive' : 'text-green-600'}">
												{log.error ? '✗' : '✓'}
											</span>
											<div class="min-w-0 flex-1">
												<div class="flex flex-wrap items-center gap-x-2 gap-y-0.5">
													<span class="font-medium">{fmtDate(log.started_at)}</span>
													<span class="text-muted-foreground">{fmtRelative(log.started_at)}</span>
													{#if log.finished_at}
														<span class="text-muted-foreground">
															{fmtDuration(log.started_at, log.finished_at)}
														</span>
													{/if}
												</div>
												{#if log.error}
													<div class="break-words text-destructive">{log.error}</div>
												{:else if log.price_changes > 0 || log.new_products > 0}
													<a
														href={syncRunUrl(store.id, log)}
														title="Show the games this sync added or changed"
														class="text-muted-foreground hover:text-foreground hover:underline"
													>
														+{log.new_products} new · {log.price_changes} price changes
													</a>
												{:else}
													<div class="text-muted-foreground">
														+{log.new_products} new · {log.price_changes} price changes
													</div>
												{/if}
											</div>
										</div>
									{/each}
								</div>
							{/if}
						{/if}
					</div>
				</Card.Root>
			{/each}
		</div>
	{/if}

	<!-- Add store -->
	<Card.Root>
		<Card.Header class="pb-3">
			<Card.Title>Add store</Card.Title>
			<Card.Description>
				Paste the shop URL — or a category page URL — and the platform is detected for you.
			</Card.Description>
		</Card.Header>
		<Card.Content class="space-y-4">
			<div class="space-y-1.5">
				<label for="add-url" class="text-xs font-medium text-muted-foreground">Shop URL</label>
				<div class="flex gap-2">
					<Input
						id="add-url"
						bind:value={urlInput}
						placeholder="https://example-shop.com/product-category/board-games/"
						oninput={() => {
							detected = null;
							addError = '';
						}}
						onkeydown={(e) => e.key === 'Enter' && runDetect()}
						aria-invalid={!!urlError}
					/>
					<Button variant="outline" onclick={runDetect} disabled={detecting || !urlInput.trim()}>
						<Search class="size-4 {detecting ? 'animate-pulse' : ''}" />
						{detecting ? 'Checking…' : 'Check'}
					</Button>
				</div>
				{#if urlError}
					<p class="flex items-center gap-1 text-xs text-destructive">
						<TriangleAlert class="size-3.5" />
						{urlError}
					</p>
				{/if}
			</div>

			{#if detected}
				<div
					class="space-y-2 rounded-lg border p-3 {detected.type
						? 'border-green-500/30 bg-green-500/5'
						: 'border-amber-500/30 bg-amber-500/5'}"
				>
					{#if detected.type}
						<p
							class="flex items-center gap-1.5 text-sm font-medium text-green-600 dark:text-green-400"
						>
							<Check class="size-4" />
							{PLATFORM_LABELS[detected.type] ?? detected.type} detected
						</p>
						{#if detected.sample_titles?.length}
							<ul class="space-y-0.5 text-xs text-muted-foreground">
								{#each detected.sample_titles.slice(0, 3) as t}
									<li class="truncate">· {t}</li>
								{/each}
							</ul>
						{/if}
					{:else}
						<p class="flex items-center gap-1.5 text-sm font-medium text-amber-600">
							<TriangleAlert class="size-4" /> Couldn't detect the platform
						</p>
						<p class="text-xs text-muted-foreground">{detected.detail}</p>
						<p class="text-xs text-muted-foreground">
							Pick a platform below and try a sync — it may just be blocking automated checks.
						</p>
					{/if}
					{#if detected.matches?.length}
						<p class="text-xs text-muted-foreground">
							Already tracked as
							<span class="font-medium text-foreground">
								{detected.matches
									.map((id) => stores.find((s) => s.id === id)?.name ?? id)
									.join(', ')}
							</span>.
						</p>
					{/if}
					{#if detected.id_taken && addMode === 'new'}
						<p class="flex items-center gap-1.5 text-xs text-amber-600">
							<TriangleAlert class="size-3.5" /> A store with id
							<code class="rounded bg-muted px-1">{detected.id}</code> already exists — change the id
							below.
						</p>
					{/if}
				</div>

				{#if stores.length > 0}
					<fieldset class="space-y-2">
						<legend class="text-xs font-medium text-muted-foreground">What to do with it</legend>
						<label class="flex items-start gap-2 text-sm">
							<input type="radio" bind:group={addMode} value="existing" class="mt-1" />
							<span>
								Add this URL to an existing store
								<span class="block text-xs text-muted-foreground">
									Its listings join that store's catalog and sync with it.
								</span>
							</span>
						</label>
						<label class="flex items-start gap-2 text-sm">
							<input type="radio" bind:group={addMode} value="new" class="mt-1" />
							<span>
								Add it as a new store
								<span class="block text-xs text-muted-foreground">
									A separate store with its own colour, schedule and price history.
								</span>
							</span>
						</label>
					</fieldset>
				{/if}

				{#if addMode === 'existing' && stores.length > 0}
					<div class="grid gap-3 sm:grid-cols-2">
						<div class="space-y-1.5">
							<label for="attach-store" class="text-xs font-medium text-muted-foreground">
								Store
							</label>
							<select
								id="attach-store"
								bind:value={targetStoreId}
								class="h-9 w-full rounded-md border bg-background px-3 text-sm focus:ring-2 focus:ring-ring focus:outline-none"
							>
								{#each stores as s}
									<option value={s.id}>{s.name} — {hostOf(s.base_url)}</option>
								{/each}
							</select>
							{#if targetStore && hostOf(targetStore.base_url) !== hostOf(detected.base_url)}
								<p class="flex items-center gap-1 text-[0.7rem] text-amber-600">
									<TriangleAlert class="size-3" />
									That store points at {hostOf(targetStore.base_url)}, not {hostOf(
										detected.base_url
									)}.
								</p>
							{/if}
						</div>
						<div class="space-y-1.5">
							<label for="attach-path" class="text-xs font-medium text-muted-foreground">
								Category path
							</label>
							<Input id="attach-path" bind:value={newStore.collection_path} />
							{#if targetHasPath}
								<p class="flex items-center gap-1 text-[0.7rem] text-amber-600">
									<TriangleAlert class="size-3" /> That store already syncs this path.
								</p>
							{/if}
						</div>
					</div>

					<div class="flex flex-wrap items-center gap-2 border-t pt-3">
						<Button onclick={attachUrl} disabled={adding || targetHasPath}>
							{adding ? 'Adding…' : `Add URL to ${targetStore?.name ?? 'store'}`}
						</Button>
						<Button variant="ghost" onclick={resetAdd} disabled={adding}>Cancel</Button>
						<span class="text-xs text-muted-foreground">
							Nothing is fetched until you run a sync.
						</span>
					</div>
				{:else}
					<div class="grid gap-3 sm:grid-cols-2">
						<div class="space-y-1.5">
							<label for="add-name" class="text-xs font-medium text-muted-foreground">
								Display name
							</label>
							<Input
								id="add-name"
								bind:value={newStore.name}
								placeholder={detected.name || 'Shop name'}
							/>
							<p class="text-[0.7rem] text-muted-foreground">
								Blank uses <span class="font-medium">{detected.name}</span>.
							</p>
						</div>
						<div class="space-y-1.5">
							<label for="add-id" class="text-xs font-medium text-muted-foreground">Store id</label>
							<Input id="add-id" bind:value={newStore.id} placeholder={detected.id || 'my-shop'} />
							<p class="text-[0.7rem] text-muted-foreground">
								Lowercase letters, numbers, dashes. Can't be changed later.
							</p>
						</div>
						<div class="space-y-1.5">
							<label for="add-type" class="text-xs font-medium text-muted-foreground"
								>Platform</label
							>
							<select
								id="add-type"
								bind:value={newStore.type}
								onchange={() => (newStore.collection_path = defaultPathFor(newStore.type))}
								class="h-9 w-full rounded-md border bg-background px-3 text-sm focus:ring-2 focus:ring-ring focus:outline-none"
							>
								{#each storeTypes as t}
									<option value={t.type}>{PLATFORM_LABELS[t.type] ?? t.type}</option>
								{/each}
							</select>
						</div>
						<div class="space-y-1.5">
							<label for="add-path" class="text-xs font-medium text-muted-foreground">
								Category path
							</label>
							<Input
								id="add-path"
								bind:value={newStore.collection_path}
								placeholder={defaultPathFor(newStore.type)}
							/>
							<p class="text-[0.7rem] text-muted-foreground">
								Leave <code class="rounded bg-muted px-1">/</code> to sync the whole catalog.
							</p>
						</div>
					</div>

					{#if newStore.type === 'json_api'}
						{#key detected}
							<JsonApiMapping
								baseUrl={newStore.base_url}
								collectionPath={newStore.collection_path}
								result={detected?.json_api}
								bind:config={jsonApiConfig}
							/>
						{/key}
					{/if}

					<div class="flex flex-wrap items-center gap-2 border-t pt-3">
						<Button onclick={submitAdd} disabled={adding}>
							{adding ? 'Adding…' : 'Add store'}
						</Button>
						<Button variant="ghost" onclick={resetAdd} disabled={adding}>Cancel</Button>
						<span class="text-xs text-muted-foreground">
							Nothing is fetched until you run a sync.
						</span>
					</div>
				{/if}
			{/if}

			{#if addError}
				<p class="flex items-center gap-1 text-sm text-destructive">
					<TriangleAlert class="size-4" />
					{addError}
				</p>
			{/if}
		</Card.Content>
	</Card.Root>

	<!-- Browse products -->
	<Card.Root>
		<Card.Header><Card.Title>Browse products</Card.Title></Card.Header>
		<Card.Content class="space-y-3">
			<div class="flex gap-2">
				<select bind:value={selectedStore} class="rounded border bg-background px-3 py-2 text-sm">
					<option value="">Select store…</option>
					{#each stores as s}<option value={s.id}>{s.name}</option>{/each}
				</select>
				<Input
					bind:value={productQuery}
					placeholder="Search products…"
					onkeydown={(e) => e.key === 'Enter' && searchStore()}
				/>
				<Button onclick={searchStore} disabled={productSearching}>
					{productSearching ? '…' : 'Search'}
				</Button>
			</div>

			{#if products.length > 0}
				<div class="max-h-96 divide-y overflow-y-auto rounded-md border">
					{#each products as p}
						<div class="flex items-center justify-between px-4 py-2 text-sm hover:bg-muted/50">
							<div>
								<a href={p.url} target="_blank" class="font-medium hover:underline">{p.title}</a>
							</div>
							<div class="flex items-center gap-3">
								<Button size="sm" variant="outline" href="/games/{p.game_id}">History</Button>
								<Button
									size="sm"
									variant={watchStore.has(p.id) ? 'secondary' : 'default'}
									onclick={() => watch(p)}
								>
									{watchStore.has(p.id) ? 'Watching' : '+ Watch'}
								</Button>
							</div>
						</div>
					{/each}
				</div>
			{/if}
		</Card.Content>
	</Card.Root>
</div>
