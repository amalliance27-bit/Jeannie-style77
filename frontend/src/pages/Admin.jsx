import React, { useEffect, useState } from 'react';
import { Link, NavLink, Navigate, Routes, Route, useNavigate } from 'react-router-dom';
import { useApp } from '@/contexts/AppContext';
import { Input } from '@/components/ui/input';
import { Label } from '@/components/ui/label';
import { Textarea } from '@/components/ui/textarea';
import { toast } from 'sonner';
import { Trash2, Edit3, Plus, X, Share2, RefreshCw, Check } from 'lucide-react';
import AdminSocial from './AdminSocial';
import AdminSettings from './AdminSettings';
import Lightbox from '@/components/Lightbox';

function AdminShell({ children }) {
  const { user, logout } = useApp();
  if (!user || user.role !== 'admin') return <Navigate to="/login" replace />;
  return (
    <div className="max-w-7xl mx-auto px-6 md:px-10 py-12" data-testid="admin-shell">
      <div className="flex justify-between items-end border-b border-border pb-6 mb-10">
        <div>
          <span className="overline text-accent">Admin Console</span>
          <h1 className="font-display text-4xl mt-2">JJBSTYLISH Operations</h1>
        </div>
        <button onClick={logout} className="overline link-underline" data-testid="admin-logout">Sign Out</button>
      </div>
      <nav className="flex gap-6 md:gap-8 border-b border-border mb-10 overflow-x-auto -mx-6 px-6 md:mx-0 md:px-0">
        {[
          { to: '/admin', label: 'Dashboard', end: true },
          { to: '/admin/products', label: 'Products' },
          { to: '/admin/consignments', label: 'Consignments' },
          { to: '/admin/orders', label: 'Orders' },
          { to: '/admin/social', label: 'Social' },
          { to: '/admin/settings', label: 'Settings' },
        ].map((n) => (
          <NavLink key={n.to} to={n.to} end={n.end} className={({ isActive }) => `overline pb-3 whitespace-nowrap ${isActive ? 'border-b-2 border-foreground' : 'text-muted-foreground'}`} data-testid={`admin-nav-${n.label}`}>{n.label}</NavLink>
        ))}
      </nav>
      {children}
    </div>
  );
}

function Dashboard() {
  const { api } = useApp();
  const [s, setS] = useState({});
  useEffect(() => { api.get('/admin/stats').then((r) => setS(r.data)).catch(() => {}); }, [api]);
  const cards = [
    { k: 'products', label: 'Products' },
    { k: 'users', label: 'Users' },
    { k: 'orders', label: 'Orders' },
    { k: 'consignments', label: 'Consignments' },
    { k: 'pending_consignments', label: 'Pending Reviews' },
  ];
  return (
    <div className="grid grid-cols-2 md:grid-cols-5 gap-6" data-testid="admin-dashboard">
      {cards.map((c) => (
        <div key={c.k} className="border border-border p-6">
          <div className="overline text-muted-foreground">{c.label}</div>
          <div className="font-display text-4xl mt-3" data-testid={`stat-${c.k}`}>{s[c.k] ?? '—'}</div>
        </div>
      ))}
    </div>
  );
}

function ProductForm({ initial, onSave, onCancel }) {
  const [f, setF] = useState(initial || { title: '', designer: '', category: 'Handbags', price: 0, condition: 'Excellent', description: '', images: [], authenticated: true, in_stock: true });
  const upd = (k, v) => setF((s) => ({ ...s, [k]: v }));
  const { api } = useApp();
  const [preview, setPreview] = useState(null); // { studio, tryons, selected:Set }
  const [genLoading, setGenLoading] = useState(false);
  const [zoom, setZoom] = useState(null); // { images, index }
  const B = process.env.REACT_APP_BACKEND_URL;

  const handlePlainFile = async (e) => {
    // Direct upload — NO AI, NO try-on generation, NO credit usage.
    // Used for pre-processed photos or when the user just wants to add
    // a picture straight to the product.
    const file = e.target.files?.[0];
    if (!file) { toast.error('No file selected'); return; }
    e.target.value = '';
    try {
      const fd = new FormData(); fd.append('file', file);
      const { data: up } = await api.post('/uploads', fd, { headers: { 'Content-Type': 'multipart/form-data' } });
      if (!up || !up.url) throw new Error('Server returned no URL');
      // Use RELATIVE path — browser resolves it against the current domain.
      // This works whether REACT_APP_BACKEND_URL is set at build time or not.
      const imgUrl = up.url;
      setF((s) => ({ ...s, images: [...(s.images || []), imgUrl] }));
      toast.success('Image added');
    } catch (err) {
      const msg = err?.response?.data?.detail || err?.message || 'Unknown error';
      toast.error('Upload failed: ' + String(msg).slice(0, 120));
      console.error('handlePlainFile error:', err);
    }
  };

  const handleFile = async (e) => {
    const file = e.target.files?.[0]; if (!file) return;
    e.target.value = '';
    const fd = new FormData(); fd.append('file', file);
    // Simple direct upload path (no try-on) — used when user hits Skip AI
    upd('_pending_file', fd);
    setGenLoading(true); setPreview({ studio: null, tryons: [], selected: new Set() });
    try {
      // Start async job (returns immediately with job_id — bypasses 60s ingress timeout)
      const fd2 = new FormData(); fd2.append('file', file); fd2.append('variants', '2'); fd2.append('category', f.category || '');
      const { data: startResp } = await api.post('/admin/images/tryons/start', fd2, { headers: { 'Content-Type': 'multipart/form-data' }, timeout: 30000 });
      const jobId = startResp.job_id;
      // Poll for completion — every 3s, up to 3 minutes
      const start = Date.now();
      let data = null;
      while (Date.now() - start < 180000) {
        await new Promise((r) => setTimeout(r, 3000));
        try {
          const { data: st } = await api.get(`/admin/images/tryons/status/${jobId}`, { timeout: 15000 });
          if (st.status === 'done') { data = st.result; break; }
          if (st.status === 'error') { throw new Error(st.error || 'Job failed'); }
        } catch (pollErr) {
          if (pollErr.response && pollErr.response.status === 404) throw pollErr;
          // transient network error — continue polling
        }
      }
      if (!data) throw new Error('Timed out waiting for AI images');
      const all = [];
      // Studio (background-removed cutout — NO model) — clearly labelled + tagged
      if (data.studio) all.push({ ...data.studio, label: 'Product Only (no model)', kind: 'studio' });
      // AI on-model try-on variants
      (data.tryons || []).forEach((t, i) => all.push({ ...t, label: `On Model ${String.fromCharCode(65 + i)}`, kind: 'tryon' }));
      // NEVER pre-select the studio shot. Only pre-select try-on variants (max 1)
      // so the default action produces a model-worn image, not a background-removed cutout.
      const sel = new Set();
      const firstTryonIdx = all.findIndex((x) => x.kind === 'tryon');
      if (firstTryonIdx !== -1) sel.add(firstTryonIdx);
      const tryonCount = (data.tryons || []).length;
      if (tryonCount === 0) {
        toast.warning('AI could not place this item on a model. Only a background-removed shot is available — try a cleaner photo for on-model results.');
      }
      setPreview({ items: all, selected: sel, tryonCount });
    } catch (err) {
      // Surface the underlying reason if we know it — helps you distinguish
      // "budget exceeded" from generic network errors.
      const raw = (err && (err.message || err.response?.data?.detail?.error || err.response?.data?.error || '')) + '';
      let msg = 'AI try-on failed. You can still upload the plain photo.';
      if (/budget/i.test(raw)) {
        msg = 'AI try-on failed — Emergent LLM key BUDGET EXCEEDED. Top up your Universal Key balance to resume (Profile → Universal Key → Add Balance).';
      } else if (/rate.?limit|429/i.test(raw)) {
        msg = 'AI try-on failed — Nano Banana is rate-limiting. Wait 30 seconds and retry.';
      } else if (/timed out|timeout/i.test(raw)) {
        msg = 'AI try-on timed out. Try uploading a smaller or clearer photo.';
      }
      toast.error(msg);
      // fallback: plain upload
      try {
        const { data: up } = await api.post('/uploads', fd, { headers: { 'Content-Type': 'multipart/form-data' } });
        if (up?.url) setF((s) => ({ ...s, images: [...(s.images || []), up.url] }));
      } catch { toast.error('Upload failed'); }
      setPreview(null);
    } finally { setGenLoading(false); }
  };

  const toggleSel = (idx) => setPreview((p) => {
    const sel = new Set(p.selected); if (sel.has(idx)) sel.delete(idx); else sel.add(idx);
    return { ...p, selected: sel };
  });

  const commitPreview = () => {
    const urls = (preview.items || []).filter((_, i) => preview.selected.has(i)).map((it) => `${B}${it.url}`);
    if (urls.length === 0) { toast.info('Select at least one image'); return; }
    upd('images', [...(f.images || []), ...urls]);
    setPreview(null);
    toast.success(`Added ${urls.length} image${urls.length>1?'s':''}`);
  };
  return (
    <div className="border border-border p-6 mb-8" data-testid="product-form">
      <div className="grid grid-cols-2 gap-4">
        <Input placeholder="Title" value={f.title} onChange={(e) => upd('title', e.target.value)} data-testid="pf-title" />
        <Input placeholder="Designer" value={f.designer} onChange={(e) => upd('designer', e.target.value)} data-testid="pf-designer" />
        <select value={f.category} onChange={(e) => upd('category', e.target.value)} className="border border-border p-2" data-testid="pf-category">
          {['Handbags','Watches','Jewelry','Shoes','Women','Men','Accessories'].map((c) => <option key={c}>{c}</option>)}
        </select>
        <Input type="number" placeholder="Price" value={f.price} onChange={(e) => upd('price', parseFloat(e.target.value)||0)} data-testid="pf-price" />
        <select value={f.condition} onChange={(e) => upd('condition', e.target.value)} className="border border-border p-2" data-testid="pf-condition">
          {['Pristine','Excellent','Very Good','Good','Fair'].map((c) => <option key={c}>{c}</option>)}
        </select>
        <Input placeholder="Size" value={f.size||''} onChange={(e) => upd('size', e.target.value)} data-testid="pf-size" />
        <Input placeholder="Color" value={f.color||''} onChange={(e) => upd('color', e.target.value)} />
        <Input placeholder="Material" value={f.material||''} onChange={(e) => upd('material', e.target.value)} />
      </div>
      <Textarea placeholder="Description" value={f.description} onChange={(e) => upd('description', e.target.value)} className="mt-4" rows={3} data-testid="pf-description" />
      <div className="mt-4">
        <Label className="overline">Images</Label>
        <div className="flex flex-wrap gap-3 mt-2">
          {(f.images || []).map((src, i) => (
            <div key={i} className="relative w-20 h-24 bg-muted group">
              <img src={src} alt="" className="w-full h-full object-cover cursor-zoom-in" onClick={() => setZoom({ images: (f.images || []).map((u) => ({ url: u })), index: i })} data-testid={`pf-img-${i}`} />
              <button onClick={() => upd('images', f.images.filter((_, j) => j !== i))} className="absolute -top-2 -right-2 bg-foreground text-background rounded-full p-1"><X size={10} /></button>
            </div>
          ))}
          <label className="w-20 h-24 border border-dashed border-border flex flex-col items-center justify-center cursor-pointer gap-1" data-testid="pf-upload-plain" title="Upload a photo without AI processing (no credit cost)">
            <Plus size={14} />
            <span className="text-[8px] font-medium tracking-wider uppercase text-muted-foreground">Upload</span>
            <input type="file" accept="image/*" onChange={handlePlainFile} className="hidden" />
          </label>
          <label className="w-20 h-24 border border-dashed border-accent flex flex-col items-center justify-center cursor-pointer gap-1 bg-accent/5" data-testid="pf-upload" title="Upload + AI Studio (Nano Banana on-model shots — uses LLM credits)">
            <Plus size={14} className="text-accent" />
            <span className="text-[8px] font-medium tracking-wider uppercase text-accent">AI Studio</span>
            <input type="file" accept="image/*" onChange={handleFile} className="hidden" />
          </label>
        </div>
      </div>
      <div className="mt-4 flex items-center gap-3">
        <label className="inline-flex items-center gap-2 cursor-pointer select-none" data-testid="pf-instock-label">
          <input type="checkbox" checked={!!f.in_stock} onChange={(e) => upd('in_stock', e.target.checked)} data-testid="pf-instock" className="w-4 h-4" />
          <span className="text-sm font-light">
            {f.in_stock ? 'Published — visible on storefront' : 'Draft — hidden from storefront (check to publish)'}
          </span>
        </label>
      </div>
      <div className="mt-6 flex gap-3">
        <button onClick={() => onSave(f)} className="bg-foreground text-background px-6 py-3 overline" data-testid="pf-save">Save</button>
        <button onClick={onCancel} className="overline link-underline">Cancel</button>
      </div>

      {(genLoading || preview) && (
        <div className="fixed inset-0 bg-black/60 backdrop-blur-sm z-50 flex items-center justify-center p-4" data-testid="preview-modal">
          <div className="bg-background w-full max-w-5xl max-h-[90vh] overflow-y-auto p-6 md:p-8">
            <div className="flex justify-between items-start mb-6">
              <div>
                <h3 className="font-display text-2xl">AI Image Studio</h3>
                <p className="text-xs font-light text-muted-foreground mt-1">Select the variants you want to add to this product.</p>
              </div>
              <button onClick={() => !genLoading && setPreview(null)} className="p-2" data-testid="preview-close"><X size={18} /></button>
            </div>
            {genLoading ? (
              <div className="py-24 text-center">
                <div className="animate-pulse font-display text-xl">Generating studio shot + try-on models…</div>
                <p className="mt-3 text-sm font-light text-muted-foreground">This takes 15–45 seconds. Nano Banana is composing your on-model editorial spread.</p>
              </div>
            ) : (
              <>
                {(preview?.items?.length || 0) === 0 && (
                  <p className="font-light text-muted-foreground py-12 text-center">No variants generated. Try re-uploading a cleaner flat-lay photo.</p>
                )}
                {preview?.tryonCount === 0 && (preview?.items?.length || 0) > 0 && (
                  <div className="mb-4 border border-amber-400 bg-amber-50 text-amber-900 px-4 py-3 text-sm" data-testid="tryon-failed-warning">
                    <strong>Heads up:</strong> the AI could not place this item on a model this time. Only a background-removed cutout is available below. For on-model shots, try a cleaner or higher-resolution flat-lay photo.
                  </div>
                )}
                <div className="grid grid-cols-2 md:grid-cols-3 lg:grid-cols-5 gap-3">
                  {(preview?.items || []).map((it, i) => {
                    const selected = preview.selected.has(i);
                    const isStudio = it.kind === 'studio';
                    return (
                      <div key={i} className={`border-2 ${selected ? 'border-accent' : 'border-transparent'} p-1 relative`} data-testid={`variant-${i}`}>
                        <div className="aspect-[4/5] bg-muted overflow-hidden relative group cursor-zoom-in" onClick={() => setZoom({ images: preview.items.map((x) => ({ url: `${B}${x.url}`, label: x.label })), index: i })}>
                          <img src={`${B}${it.url}`} alt={it.label} className="w-full h-full object-cover" />
                          {isStudio && (
                            <span className="absolute top-1 left-1 bg-amber-500 text-white text-[9px] px-1.5 py-0.5 font-medium tracking-wide" data-testid={`studio-badge-${i}`}>NO MODEL</span>
                          )}
                          {!isStudio && (
                            <span className="absolute top-1 left-1 bg-emerald-600 text-white text-[9px] px-1.5 py-0.5 font-medium tracking-wide">ON MODEL</span>
                          )}
                          <div className="absolute inset-0 bg-black/0 group-hover:bg-black/20 transition flex items-center justify-center opacity-0 group-hover:opacity-100">
                            <span className="overline text-white">Click to enlarge</span>
                          </div>
                        </div>
                        <button onClick={() => toggleSel(i)} className="mt-2 flex items-center justify-between w-full" data-testid={`variant-toggle-${i}`}>
                          <span className="overline">{it.label}</span>
                          <span className={`w-4 h-4 border ${selected ? 'bg-accent border-accent' : 'border-border'} inline-flex items-center justify-center`}>
                            {selected && <Check size={10} className="text-white" strokeWidth={3} />}
                          </span>
                        </button>
                      </div>
                    );
                  })}
                </div>
                <div className="mt-8 flex justify-between items-center">
                  <span className="overline text-muted-foreground">{preview?.selected?.size || 0} selected</span>
                  <div className="flex gap-3">
                    <button onClick={() => setPreview(null)} className="overline link-underline" data-testid="preview-cancel">Cancel</button>
                    <button onClick={commitPreview} className="bg-foreground text-background px-6 py-3 overline" data-testid="preview-add">Add Selected →</button>
                  </div>
                </div>
              </>
            )}
          </div>
        </div>
      )}
      {zoom && <Lightbox images={zoom.images} startIndex={zoom.index} onClose={() => setZoom(null)} />}
    </div>
  );
}

function Products() {
  const { api } = useApp();
  const [list, setList] = useState([]);
  const [editing, setEditing] = useState(null);
  const [shareNew, setShareNew] = useState(true);
  const [busy, setBusy] = useState({}); // { [productId+action]: true }
  const [confirmDel, setConfirmDel] = useState(null); // product id awaiting delete confirmation
  const load = () => api.get('/admin/products').then((r) => setList(r.data.items || [])).catch(() => toast.error('Failed to load products'));
  useEffect(() => { load(); }, []);

  const mark = (id, action, v) => setBusy((b) => ({ ...b, [`${id}:${action}`]: v }));
  const isBusy = (id, action) => !!busy[`${id}:${action}`];

  const save = async (data) => {
    try {
      if (editing && editing.id) await api.put(`/admin/products/${editing.id}`, data);
      else await api.post(`/admin/products?share_to_social=${shareNew}`, data);
      toast.success(shareNew && !editing?.id ? 'Saved & shared to social' : 'Saved'); setEditing(null); load();
    } catch (e) { toast.error(e.response?.data?.detail || 'Save failed'); }
  };

  const doDelete = async (id) => {
    mark(id, 'del', true);
    try {
      await api.delete(`/admin/products/${id}`);
      toast.success('Product deleted');
      setConfirmDel(null);
      load();
    } catch (e) {
      toast.error(e.response?.data?.detail || 'Delete failed — session may have expired');
    } finally { mark(id, 'del', false); }
  };

  const reshare = async (id) => {
    if (isBusy(id, 'share')) return;
    mark(id, 'share', true);
    try {
      await api.post(`/admin/products/${id}/share`);
      toast.success('Shared to enabled channels');
    } catch (e) {
      toast.error(e.response?.data?.detail || 'Share failed');
    } finally { mark(id, 'share', false); }
  };

  const reprocess = async (id) => {
    if (isBusy(id, 'reproc')) return;
    mark(id, 'reproc', true);
    toast.info('Reprocessing images…');
    try {
      await api.post(`/admin/products/${id}/reprocess`);
      toast.success('Images reprocessed');
      load();
    } catch (e) {
      toast.error(e.response?.data?.detail || 'Reprocess failed');
    } finally { mark(id, 'reproc', false); }
  };

  const IconBtn = ({ onClick, title, testId, disabled, danger, children }) => (
    <button type="button" onClick={(e) => { e.stopPropagation(); if (!disabled) onClick?.(); }} disabled={disabled} title={title} aria-label={title} data-testid={testId}
      className={`inline-flex items-center justify-center min-w-[40px] h-10 px-2 border transition ${danger ? 'border-border text-destructive hover:bg-destructive hover:text-white hover:border-destructive' : 'border-border hover:bg-foreground hover:text-background'} disabled:opacity-40 disabled:cursor-not-allowed`}>
      {children}
    </button>
  );

  return (
    <div data-testid="admin-products">
      <div className="flex justify-between items-center mb-6">
        <h2 className="font-display text-2xl">Products ({list.length})</h2>
        <button onClick={() => setEditing({})} className="bg-foreground text-background px-5 py-3 overline" data-testid="new-product">+ New Product</button>
      </div>
      {editing && (
        <>
          {!editing.id && (
            <label className="flex items-center gap-3 cursor-pointer mb-4">
              <input type="checkbox" checked={shareNew} onChange={(e) => setShareNew(e.target.checked)} data-testid="share-new-toggle" />
              <span className="text-sm font-light">Auto-share to social channels after save</span>
            </label>
          )}
          <ProductForm initial={editing.id ? editing : null} onSave={save} onCancel={() => setEditing(null)} />
        </>
      )}
      <div className="space-y-2">
        {list.map((p) => (
          <div key={p.id} className="flex flex-col sm:flex-row sm:items-center gap-3 border border-border p-3" data-testid={`pp-row-${p.id}`}>
            <div className="flex items-center gap-3 flex-1 min-w-0">
              <div className="w-12 h-14 bg-muted flex-shrink-0">{p.images?.[0] && <img src={p.images[0]} alt="" className="w-full h-full object-cover" />}</div>
              <div className="flex-1 min-w-0">
                <div className="font-display truncate">{p.title}</div>
                <div className="overline text-muted-foreground truncate">{p.designer} · ${p.price.toLocaleString()}</div>
              </div>
            </div>
            <div className="flex items-center gap-2 flex-wrap sm:flex-nowrap justify-end">
              <IconBtn onClick={() => reshare(p.id)} title="Share to social" testId={`share-${p.id}`} disabled={isBusy(p.id, 'share')}>
                <Share2 size={16} strokeWidth={1.3} />
              </IconBtn>
              <IconBtn onClick={() => setEditing(p)} title="Edit product" testId={`edit-${p.id}`}>
                <Edit3 size={16} strokeWidth={1.3} />
              </IconBtn>
              <IconBtn onClick={() => reprocess(p.id)} title="Reprocess images" testId={`reproc-${p.id}`} disabled={isBusy(p.id, 'reproc')}>
                <RefreshCw size={16} strokeWidth={1.3} className={isBusy(p.id, 'reproc') ? 'animate-spin' : ''} />
              </IconBtn>
              <IconBtn onClick={() => setConfirmDel(p.id)} title="Delete product" testId={`del-${p.id}`} disabled={isBusy(p.id, 'del')} danger>
                <Trash2 size={16} strokeWidth={1.3} />
              </IconBtn>
            </div>
          </div>
        ))}
      </div>
      {confirmDel && (
        <div className="fixed inset-0 bg-black/70 z-50 flex items-center justify-center p-4" data-testid="confirm-del-modal" onClick={() => setConfirmDel(null)}>
          <div className="bg-background p-6 md:p-8 max-w-md w-full" onClick={(e) => e.stopPropagation()}>
            <h3 className="font-display text-2xl">Delete Product?</h3>
            <p className="mt-2 text-sm font-light text-muted-foreground">This will remove the product permanently. This cannot be undone.</p>
            <div className="mt-6 flex justify-end gap-3">
              <button type="button" onClick={() => setConfirmDel(null)} className="overline link-underline px-3 py-2" data-testid="del-cancel">Cancel</button>
              <button type="button" onClick={() => doDelete(confirmDel)} disabled={isBusy(confirmDel, 'del')} className="bg-destructive text-white px-6 py-3 overline disabled:opacity-50" data-testid="del-confirm">{isBusy(confirmDel, 'del') ? 'Deleting…' : 'Delete'}</button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}

function Consignments() {
  const { api } = useApp();
  const [list, setList] = useState([]);
  const load = () => api.get('/admin/consignments').then((r) => setList(r.data || []));
  useEffect(() => { load(); }, []);  // eslint-disable-line
  const setStatus = async (id, status) => {
    try { await api.put(`/admin/consignments/${id}/status?status=${status}`); toast.success(`Marked ${status}`); load(); }
    catch (e) { toast.error('Failed'); }
  };
  return (
    <div data-testid="admin-consignments">
      <h2 className="font-display text-2xl mb-6">Consignment Queue ({list.length})</h2>
      <div className="space-y-3">
        {list.map((c) => (
          <div key={c.id} className="border border-border p-5" data-testid={`con-${c.id}`}>
            <div className="flex justify-between items-start">
              <div>
                <div className="font-display text-lg">{c.designer} — {c.category}</div>
                <div className="overline text-muted-foreground mt-1">{c.name} · {c.email} · {c.phone || '—'}</div>
              </div>
              <span className="overline text-accent">{c.status}</span>
            </div>
            <p className="mt-3 text-sm font-light">{c.description}</p>
            {c.estimated_value && <div className="mt-2 overline">Est. ${Number(c.estimated_value).toLocaleString()}</div>}
            <div className="mt-4 flex gap-2">
              {['approved','rejected','listed','paid_out'].map((s) => (
                <button key={s} onClick={() => setStatus(c.id, s)} className="overline border border-border px-3 py-1.5 hover:bg-foreground hover:text-background transition" data-testid={`set-${c.id}-${s}`}>{s}</button>
              ))}
            </div>
          </div>
        ))}
      </div>
    </div>
  );
}

function Orders() {
  const { api } = useApp();
  const [list, setList] = useState([]);
  const load = () => api.get('/admin/orders').then((r) => setList(r.data || [])).catch(() => {});
  useEffect(() => { load(); }, []);  // eslint-disable-line
  const refund = async (o) => {
    const amt = window.prompt(`Refund amount for order #${o.id.slice(0,8).toUpperCase()}? (Leave blank for full: $${o.amount})`, '');
    const reason = window.prompt('Reason for refund?', 'Requested by customer') || 'Requested by customer';
    if (!window.confirm(`Confirm refund of ${amt || 'full amount'} for ${o.payment_method} order?`)) return;
    try {
      const { data } = await api.post(`/admin/orders/${o.id}/refund`, { reason, amount: amt ? parseFloat(amt) : null });
      toast.success(`Refunded $${data.amount.toFixed(2)}`);
      load();
    } catch (e) { toast.error(e.response?.data?.detail || 'Refund failed'); }
  };
  return (
    <div data-testid="admin-orders">
      <h2 className="font-display text-2xl mb-6">Orders ({list.length})</h2>
      <div className="space-y-2">
        {list.map((o) => (
          <div key={o.id} className="border border-border p-4 flex flex-col md:flex-row md:justify-between gap-3" data-testid={`ord-${o.id}`}>
            <div className="flex-1">
              <div className="overline">#{o.id.slice(0,8).toUpperCase()} · {o.payment_method}</div>
              <div className="font-display text-lg mt-1">${o.amount?.toLocaleString()} · {o.user_email || 'guest'}</div>
              <div className="text-xs font-light text-muted-foreground mt-1">{(o.items || []).map(i => i.title).join(', ')}</div>
              {o.refund_amount && <div className="overline text-destructive mt-2">Refunded ${o.refund_amount} · {o.refund_reason}</div>}
            </div>
            <div className="flex items-center gap-3">
              <span className={`overline ${o.status === 'refunded' ? 'text-destructive' : 'text-accent'}`}>{o.status}</span>
              {o.status !== 'refunded' && o.status !== 'cancelled' && (
                <button onClick={() => refund(o)} className="overline border border-border px-3 py-1.5 hover:bg-destructive hover:text-white hover:border-destructive transition" data-testid={`refund-${o.id}`}>Refund</button>
              )}
            </div>
          </div>
        ))}
      </div>
    </div>
  );
}

export default function Admin() {
  return (
    <AdminShell>
      <Routes>
        <Route index element={<Dashboard />} />
        <Route path="products" element={<Products />} />
        <Route path="consignments" element={<Consignments />} />
        <Route path="orders" element={<Orders />} />
        <Route path="social" element={<AdminSocial />} />
        <Route path="settings" element={<AdminSettings />} />
      </Routes>
    </AdminShell>
  );
}
