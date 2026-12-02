import { useEffect, useRef, useState } from 'react';
import {
  Box, Check, ChevronLeft, ChevronRight, CircleAlert, ExternalLink, File, Folder,
  GitBranch, GitPullRequest, Image as ImageIcon, Layers3, LoaderCircle, LogOut,
  Pause, Play, ScanLine, Upload, X,
} from 'lucide-react';

async function api(path, body) {
  const response = await fetch('/api/' + path, body === undefined ? undefined : {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    throw Object.assign(new Error(data.error || 'The server could not complete this request.'), {
      status: response.status,
    });
  }
  return data;
}

function Brand() {
  return <div className="brand"><span className="brand-mark"><Layers3 size={21} /></span>OnlineCommit</div>;
}

function SignIn({ onSignIn, checking, initialError }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  async function login(event) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    setBusy(true);
    setError('');
    try {
      onSignIn(await api('login', Object.fromEntries(form)));
    } catch (failure) {
      setError(failure.message);
    } finally {
      setBusy(false);
    }
  }
  return (
    <main className="signin">
      <section className="signin-art">
        <Brand />
        <div className="art-content">
          <div className="art-stack" aria-hidden="true">
            <span className="art-tile first"><Folder size={30} /></span>
            <span className="art-tile second"><ImageIcon size={36} /></span>
            <span className="art-tile third"><GitPullRequest size={33} /></span>
          </div>
          <h1>Game assets,<br />ready for review.</h1>
          <p>Upload a batch, inspect visual changes, and send it to GitHub for review.</p>
        </div>
      </section>
      <section className="signin-panel">
        {checking ? <p role="status">Checking your session…</p> : (
          <form className="signin-form" onSubmit={login}>
            <h2>Sign in</h2>
            <p>Use the collaborator account supplied by your maintainer.</p>
            <label>Username<input name="username" autoComplete="username" required /></label>
            <label>Password<input name="password" type="password" autoComplete="current-password" required /></label>
            {(error || initialError) && <Notice>{error || initialError}</Notice>}
            <button className="primary" disabled={busy}>
              {busy && <LoaderCircle className="spin" size={18} />} Sign in
            </button>
          </form>
        )}
      </section>
    </main>
  );
}

function Notice({ children }) {
  return <div className="notice" role="alert"><CircleAlert size={17} /> <span>{children}</span></div>;
}

function encode(file) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onerror = () => reject(new Error('Could not read ' + file.name));
    reader.onload = () => resolve(String(reader.result).split(',')[1]);
    reader.readAsDataURL(file);
  });
}

function formatSize(size) {
  if (size < 1024) return size + ' B';
  if (size < 1024 * 1024) return (size / 1024).toFixed(1) + ' KB';
  return (size / (1024 * 1024)).toFixed(1) + ' MB';
}

function PreviewPane({ label, asset, frame, blank }) {
  const image = asset?.frames?.[frame];
  return (
    <div className="preview-pane">
      <div className="preview-caption">
        <strong>{label}</strong>
        {asset?.width != null && <span>{asset.width} × {asset.height}</span>}
      </div>
      <div className="preview-image">
        {image?.src ? <img src={image.src} alt={label + ', frame ' + (frame + 1)} /> :
          <span>{asset ? 'No image for this frame' : blank}</span>}
      </div>
      {image?.duration > 0 && <div className="frame-duration">{image.duration} ms</div>}
    </div>
  );
}

function AssetReview({ file }) {
  const [view, setView] = useState(file.exists ? 'compare' : 'asset');
  const [frame, setFrame] = useState(0);
  const [playing, setPlaying] = useState(false);
  const after = file.after?.frames ?? [];
  const before = file.before?.frames ?? [];
  const difference = file.diff?.frames?.[frame];
  const count = view === 'asset' ? after.length : Math.max(before.length, after.length, file.diff?.frames?.length ?? 0);
  useEffect(() => {
    if (!playing || count < 2) return;
    const delay = after[frame]?.duration ?? before[frame]?.duration ?? 100;
    const timer = window.setTimeout(() => setFrame((frame + 1) % count), Math.max(16, delay));
    return () => window.clearTimeout(timer);
  }, [playing, count, frame, after, before]);

  function selectView(nextView) {
    setPlaying(false);
    setFrame(0);
    setView(nextView);
  }

  return (
    <>
      <div className="review-heading">
        <div className="file-review-name">
          <h3>{file.path.split('/').at(-1)}</h3>
          <p>{file.path}</p>
        </div>
        <span className={file.exists ? 'pill replace' : 'pill'}>{file.exists ? 'Replacement' : 'New asset'}</span>
      </div>
      {file.exists && (
        <div className="view-tabs" role="group" aria-label="Preview view">
          <button aria-pressed={view === 'compare'} onClick={() => selectView('compare')}>Side by side</button>
          <button aria-pressed={view === 'diff'} disabled={!file.diff} onClick={() => selectView('diff')}>Changes</button>
          <button aria-pressed={view === 'asset'} onClick={() => selectView('asset')}>Staged asset</button>
        </div>
      )}
      <div className={'previews ' + (view === 'compare' ? 'paired' : '')}>
        {view === 'compare' && <PreviewPane label="Repository version" asset={file.before} frame={frame} blank="Preview unavailable" />}
        {view !== 'diff' && <PreviewPane label="Staged version" asset={file.after} frame={frame} blank="Preview unavailable" />}
        {view === 'diff' && <PreviewPane label="Highlighted changes" asset={file.diff} frame={frame} blank="Comparison unavailable" />}
      </div>
      {view === 'diff' && difference && (
        <div className="diff-details">
          <span><i aria-hidden="true" /> {difference.changed ? 'Changes in this frame' : 'No changes in this frame'}</span>
          {difference.beforeDuration !== difference.afterDuration && (
            <span>Timing {difference.beforeDuration ?? '—'} ms before, {difference.afterDuration ?? '—'} ms staged</span>
          )}
        </div>
      )}
      {count > 1 && (
        <div className="animation" aria-label="Animation controls">
          <button className="icon-button" aria-label={playing ? 'Pause animation' : 'Play animation'} onClick={() => setPlaying(!playing)}>
            {playing ? <Pause size={17} /> : <Play size={17} />}
          </button>
          <button className="icon-button" aria-label="Previous frame" onClick={() => { setPlaying(false); setFrame((frame + count - 1) % count); }}><ChevronLeft size={18} /></button>
          <span>Frame {frame + 1} of {count}</span>
          <button className="icon-button" aria-label="Next frame" onClick={() => { setPlaying(false); setFrame((frame + 1) % count); }}><ChevronRight size={18} /></button>
        </div>
      )}
      {file.warnings?.length > 0 && (
        <ul className="warnings">{file.warnings.map((warning, index) => <li key={index}>{warning}</li>)}</ul>
      )}
    </>
  );
}

function Workspace({ session, onSignOut }) {
  const [items, setItems] = useState([]);
  const [selected, setSelected] = useState(null);
  const [review, setReview] = useState(null);
  const [pull, setPull] = useState(null);
  const [busy, setBusy] = useState('');
  const [error, setError] = useState('');
  const [dragging, setDragging] = useState(false);
  const input = useRef(null);
  const nextId = useRef(0);

  function clearReview() {
    setReview(null);
    setError('');
    setPull(null);
  }

  function addFiles(list) {
    if (busy || !list?.length) return;
    const intake = Array.from(list, file => ({
      id: nextId.current++,
      path: file.webkitRelativePath || file.name,
      file,
    }));
    setItems(previous => [...previous, ...intake]);
    setSelected(selected ?? intake[0].id);
    clearReview();
  }

  function remove(id) {
    const remaining = items.filter(item => item.id !== id);
    setItems(remaining);
    if (id === selected) setSelected(remaining[0]?.id ?? null);
    clearReview();
  }

  async function preview(event) {
    event.preventDefault();
    setError('');
    setReview(null);
    setPull(null);
    if (items.length > 32 || items.some(item => item.file.size > 20 * 1024 ** 2) ||
        items.reduce((total, item) => total + item.file.size, 0) > 40 * 1024 ** 2) {
      setError('Stage up to 32 files, 20 MiB per file and 40 MiB per batch.');
      return;
    }
    setBusy('preview');
    try {
      const files = await Promise.all(items.map(async item => ({
        path: 'assets/' + item.path.trim(),
        data: await encode(item.file),
      })));
      setReview({ ...await api('preview', { files }), requestFiles: files });
    } catch (failure) {
      setError(failure.message);
    } finally {
      setBusy('');
    }
  }

  async function submit() {
    setError('');
    setBusy('submit');
    try {
      setPull(await api('submit', { files: review.requestFiles, snapshot: review.snapshot }));
      setItems([]);
      setSelected(null);
      setReview(null);
    } catch (failure) {
      setError(failure.message);
    } finally {
      setBusy('');
    }
  }

  async function logout() {
    setBusy('logout');
    try {
      await api('logout', {});
      onSignOut();
    } catch (failure) {
      setError(failure.message);
      setBusy('');
    }
  }

  const selectedItem = items.find(item => item.id === selected);
  const result = review?.files.find(file => file.path === 'assets/' + selectedItem?.path.trim());

  return (
    <>
      <header className="topbar">
        <div className="topbar-inner">
          <Brand />
          <div className="account">
            <span className="avatar" aria-hidden="true">{session.username.slice(0, 2).toUpperCase()}</span>
            <span className="account-name">{session.username}</span>
            <button className="signout" onClick={logout} disabled={!!busy} aria-label="Sign out"><LogOut size={17} /> <span>Sign out</span></button>
          </div>
        </div>
      </header>
      <main className="workspace">
        <div className="workspace-heading">
          <div>
            <div className="repository"><Box size={17} /> {session.repository}</div>
            <h1>Asset workspace</h1>
            <p>Stage files, review what changed, and submit them for approval.</p>
          </div>
          <div className="branch"><GitBranch size={17} /> <code>{session.branch}</code></div>
        </div>
        {error && <Notice>{error}</Notice>}
        {pull && (
          <div className="success" role="status">
            <span className="success-icon"><Check size={20} /></span>
            <div><strong>Batch submitted for review</strong><p>Commit <code>{pull.commit.slice(0, 7)}</code></p></div>
            <a href={pull.url} target="_blank" rel="noreferrer">Pull request #{pull.number} <ExternalLink size={16} /></a>
          </div>
        )}
        <div className="workspace-grid">
          <section className="card stage" aria-labelledby="stage-title">
            <div className="card-heading">
              <span className="section-icon"><Upload size={20} /></span>
              <div><h2 id="stage-title">Stage files</h2><p>Set a destination for each asset.</p></div>
            </div>
            <div
              className={'dropzone' + (dragging ? ' dragging' : '')}
              onDragOver={event => { event.preventDefault(); if (!busy) setDragging(true); }}
              onDragLeave={() => setDragging(false)}
              onDrop={event => { event.preventDefault(); setDragging(false); addFiles(event.dataTransfer.files); }}
            >
              <Upload size={27} />
              <strong>Drop files here</strong>
              <span>or</span>
              <button type="button" onClick={() => input.current.click()} disabled={!!busy}>Browse files</button>
              <input ref={input} type="file" multiple hidden onChange={event => { addFiles(event.target.files); event.target.value = ''; }} />
            </div>
            <form onSubmit={preview}>
              <div className="file-list">
                {items.map(item => (
                  <div key={item.id} className={'staged-file' + (selected === item.id ? ' selected' : '')}>
                    <div className="staged-heading">
                      <button type="button" className="select-file" onClick={() => setSelected(item.id)} aria-pressed={selected === item.id}>
                        <File size={17} /><span>{item.file.name}</span>
                      </button>
                      <span className="filesize">{formatSize(item.file.size)}</span>
                      <button type="button" className="icon-button remove-file" disabled={!!busy} onClick={() => remove(item.id)} aria-label={'Remove ' + item.file.name}><X size={17} /></button>
                    </div>
                    <label className="path-label">
                      <span className="sr-only">Destination for {item.file.name}</span>
                      <span aria-hidden="true">assets/</span>
                      <input required value={item.path} disabled={!!busy} onChange={event => {
                        const path = event.target.value;
                        setItems(previous => previous.map(entry => entry.id === item.id ? { ...entry, path } : entry));
                        clearReview();
                      }} />
                    </label>
                  </div>
                ))}
              </div>
              <div className="stage-footer">
                <span>{items.length} {items.length === 1 ? 'file' : 'files'} staged</span>
                <button className="secondary" disabled={!!busy || items.length === 0}>
                  {busy === 'preview' ? <LoaderCircle size={17} className="spin" /> : <ScanLine size={17} />}
                  {busy === 'preview' ? 'Loading preview…' : review ? 'Refresh preview' : 'Preview batch'}
                </button>
              </div>
            </form>
          </section>
          <section className="card review" aria-labelledby="review-title">
            <div className="card-heading">
              <span className="section-icon"><Layers3 size={20} /></span>
              <div>
                <h2 id="review-title">Review changes</h2>
                {review ? <p>Baseline <code>{review.baseline.ref}</code> at <code>{review.baseline.sha.slice(0, 7)}</code></p> : <p>Preview your batch before opening a pull request.</p>}
              </div>
            </div>
            <div className="review-content" aria-busy={busy === 'preview'}>
              {result ? <AssetReview key={selected + ':' + review.baseline.sha} file={result} /> : (
                <div className="empty-preview">
                  {busy === 'preview' ? <LoaderCircle size={27} className="spin" /> : <ImageIcon size={28} />}
                  <strong>{busy === 'preview' ? 'Rendering previews' : 'No preview yet'}</strong>
                  {busy !== 'preview' && <span>Stage files and choose Preview batch.</span>}
                </div>
              )}
            </div>
            <div className="review-footer">
              <span><GitPullRequest size={18} /> Target branch <code>main</code></span>
              <button className="primary" onClick={submit} disabled={!review || !!busy}>
                {busy === 'submit' ? <LoaderCircle size={17} className="spin" /> : <GitPullRequest size={17} />}
                {busy === 'submit' ? 'Submitting…' : 'Submit for review'}
              </button>
            </div>
          </section>
        </div>
      </main>
    </>
  );
}

export default function App() {
  const [session, setSession] = useState(null);
  const [checking, setChecking] = useState(true);
  const [error, setError] = useState('');

  useEffect(() => {
    let active = true;
    api('session').then(data => {
      if (active) setSession(data);
    }).catch(failure => {
      if (active && failure.status !== 401) setError(failure.message);
    }).finally(() => {
      if (active) setChecking(false);
    });
    return () => { active = false; };
  }, []);

  return session?.username
    ? <Workspace session={session} onSignOut={() => { setSession(null); setError(''); }} />
    : <SignIn onSignIn={setSession} checking={checking} initialError={error} />;
}
