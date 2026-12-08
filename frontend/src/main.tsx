import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { createRoot } from 'react-dom/client';
import { api, type Entry, type SystemInfo } from './api';
import './style.css';

type Route = 'home' | 'files' | 'settings';
type Prefs = { view: 'list' | 'grid'; sort: 'name' | 'size' | 'date'; descending: boolean };
type Action = 'rename' | 'copy' | 'move' | 'delete' | 'meta' | 'mkdir';
const defaults: Prefs = { view: 'list', sort: 'name', descending: false };
function readPrefs(): Prefs {
  try {
    const p = JSON.parse(localStorage.getItem('qwc:prefs') || '{}');
    return {
      view: p.view === 'grid' ? 'grid' : 'list',
      sort: ['name', 'size', 'date'].includes(p.sort) ? p.sort : 'name',
      descending: p.descending === true,
    };
  } catch {
    return defaults;
  }
}
const message = (e: unknown) => (e instanceof Error ? e.message : 'Произошла ошибка');
const join = (dir: string, name: string) => (dir ? `${dir}/${name}` : name);
const bytes = (n: number) => {
  if (!Number.isFinite(n)) return '—';
  if (n < 1024) return `${n} Б`;
  const units = ['КБ', 'МБ', 'ГБ', 'ТБ'];
  let value = n / 1024,
    i = 0;
  while (value >= 1024 && i < units.length - 1) {
    value /= 1024;
    i++;
  }
  return `${value.toLocaleString('ru-RU', { maximumFractionDigits: 1 })} ${units[i]}`;
};
const date = (s: string) => {
  const d = new Date(s);
  return isNaN(d.getTime()) ? '—' : d.toLocaleString('ru-RU', { dateStyle: 'medium', timeStyle: 'short' });
};
function Icon({ name, size = 20 }: { name: string; size?: number }) {
  const paths: Record<string, React.ReactNode> = {
    cloud: (
      <>
        <path d="M7 18h10a4 4 0 0 0 .4-8A5.5 5.5 0 0 0 7 9a4.5 4.5 0 0 0 0 9Z" />
        <path d="m9 13 3-3 3 3M12 10v6" />
      </>
    ),
    home: (
      <>
        <path d="m3 11 9-7 9 7v9h-6v-6H9v6H3z" />
      </>
    ),
    folder: <path d="M3 6a2 2 0 0 1 2-2h5l2 2h7a2 2 0 0 1 2 2v10a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z" />,
    file: (
      <>
        <path d="M6 3h8l4 4v14H6z" />
        <path d="M14 3v5h4" />
      </>
    ),
    settings: (
      <>
        <circle cx="12" cy="12" r="3" />
        <path d="M19.4 15a8 8 0 0 0 0-6l1-1.6-2-2-1.6 1a8 8 0 0 0-6 0l-1.6-1-2 2 1 1.6a8 8 0 0 0 0 6l-1 1.6 2 2 1.6-1a8 8 0 0 0 6 0l1.6 1 2-2z" />
      </>
    ),
    upload: (
      <>
        <path d="M12 16V4m-4 4 4-4 4 4" />
        <path d="M4 16v4h16v-4" />
      </>
    ),
    plus: <path d="M12 5v14M5 12h14" />,
    search: (
      <>
        <circle cx="11" cy="11" r="7" />
        <path d="m16 16 4 4" />
      </>
    ),
    more: (
      <>
        <circle cx="5" cy="12" r="1" />
        <circle cx="12" cy="12" r="1" />
        <circle cx="19" cy="12" r="1" />
      </>
    ),
    arrow: <path d="M5 12h14m-5-5 5 5-5 5" />,
    logout: (
      <>
        <path d="M10 4H5v16h5M14 8l4 4-4 4M8 12h10" />
      </>
    ),
    disk: (
      <>
        <rect x="3" y="5" width="18" height="14" rx="2" />
        <path d="M3 14h18M7 17h.01M10 17h.01" />
      </>
    ),
    list: (
      <>
        <path d="M9 6h11M9 12h11M9 18h11M4 6h1M4 12h1M4 18h1" />
      </>
    ),
    grid: (
      <>
        <rect x="4" y="4" width="6" height="6" />
        <rect x="14" y="4" width="6" height="6" />
        <rect x="4" y="14" width="6" height="6" />
        <rect x="14" y="14" width="6" height="6" />
      </>
    ),
    close: <path d="M6 6l12 12M18 6 6 18" />,
    refresh: (
      <>
        <path d="M20 7v5h-5M4 17v-5h5" />
        <path d="M5 9a7 7 0 0 1 12-2l3 5M4 12l3 5a7 7 0 0 0 12-2" />
      </>
    ),
  };
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.7"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
    >
      {paths[name]}
    </svg>
  );
}
function App() {
  const [session, setSession] = useState<'checking' | 'in' | 'out'>('checking');
  const activeSession = useRef(false);
  const generation = useRef(0);
  const refreshPending = useRef<Promise<void> | null>(null);
  const logoutPending = useRef<Promise<void> | null>(null);
  const lastRefresh = useRef(0);
  const [system, setSystem] = useState<SystemInfo | null>(null);
  const [authNote, setAuthNote] = useState('');
  const [route, setRoute] = useState<Route>(() => routeFromHash());
  const [prefs, setPrefs] = useState<Prefs>(readPrefs);
  const expire = useCallback(() => {
    const wasActive = activeSession.current;
    activeSession.current = false;
    generation.current++;
    setSystem(null);
    setSession('out');
    if (wasActive) setAuthNote('Сессия завершилась. Войдите снова.');
  }, []);
  useEffect(() => {
    const handle = () => expire();
    window.addEventListener('qwc:unauthorized', handle);
    let active = true;
    api
      .system()
      .then((data) => {
        if (active) {
          activeSession.current = true;
          lastRefresh.current = Date.now();
          setSystem(data);
          setSession('in');
        }
      })
      .catch((e) => {
        if (!active) return;
        setSession('out');
        if ((e as { status?: number }).status !== 401) setAuthNote(message(e));
      });
    const onHash = () => setRoute(routeFromHash());
    window.addEventListener('hashchange', onHash);
    return () => {
      active = false;
      window.removeEventListener('qwc:unauthorized', handle);
      window.removeEventListener('hashchange', onHash);
    };
  }, [expire]);
  const recheck = useCallback((force = false): Promise<void> => {
    if (refreshPending.current) return refreshPending.current;
    if (
      !activeSession.current ||
      document.visibilityState !== 'visible' ||
      (!force && Date.now() - lastRefresh.current < 30_000)
    )
      return Promise.resolve();
    lastRefresh.current = Date.now();
    const version = generation.current;
    const pending = api
      .system()
      .then((data) => {
        if (activeSession.current && generation.current === version) setSystem(data);
      })
      .catch((e) => {
        if (
          activeSession.current &&
          generation.current === version &&
          (e as { status?: number }).status !== 401
        )
          setAuthNote(message(e));
      })
      .finally(() => {
        if (refreshPending.current === pending) refreshPending.current = null;
      });
    refreshPending.current = pending;
    return pending;
  }, []);
  useEffect(() => {
    if (session !== 'in') return;
    const visible = () => {
      if (document.visibilityState === 'visible') recheck();
    };
    document.addEventListener('visibilitychange', visible);
    const timer = window.setInterval(() => {
      void recheck();
    }, 300_000);
    return () => {
      document.removeEventListener('visibilitychange', visible);
      window.clearInterval(timer);
    };
  }, [session, recheck]);
  useEffect(() => {
    if (session === 'in' && route === 'settings') recheck();
  }, [session, route, recheck]);
  useEffect(() => {
    try {
      localStorage.setItem('qwc:prefs', JSON.stringify(prefs));
    } catch {
      /* preferences remain in memory */
    }
  }, [prefs]);
  const navigate = (r: Route) => {
    window.location.hash = r;
    setRoute(r);
  };
  const logout = () => {
    if (logoutPending.current) return;
    activeSession.current = false;
    const version = ++generation.current;
    setSession('checking');
    const pending = (async () => {
      try {
        await refreshPending.current;
        await api.logout();
        setSession('out');
        setSystem(null);
        setAuthNote('Вы вышли из аккаунта.');
      } catch (e) {
        if ((e as { status?: number }).status !== 401 && generation.current === version) {
          activeSession.current = true;
          setSession('in');
          setAuthNote(message(e));
        }
      }
    })().finally(() => {
      if (logoutPending.current === pending) logoutPending.current = null;
    });
    logoutPending.current = pending;
  };
  if (session === 'checking')
    return (
      <div className="center-screen">
        <span className="spinner" /> Проверяем сессию…
      </div>
    );
  if (session === 'out')
    return (
      <Login
        note={authNote}
        onLogin={async (u, p) => {
          await logoutPending.current;
          await refreshPending.current;
          await api.login(u, p);
          const data = await api.system();
          generation.current++;
          lastRefresh.current = Date.now();
          activeSession.current = true;
          setSystem(data);
          setAuthNote('');
          setSession('in');
        }}
      />
    );
  return (
    <div className="app-shell">
      <aside className="sidebar">
        <a className="brand" href="#home">
          <span className="brand-mark">
            <Icon name="cloud" size={23} />
          </span>
          <span>
            QW<span>Cloud</span>
            <small>ЛИЧНОЕ ОБЛАКО</small>
          </span>
        </a>
        <div className="side-label">ПРОСТРАНСТВО</div>
        <nav className="navigation" aria-label="Основная навигация">
          {(
            [
              ['home', 'Обзор', 'home'],
              ['files', 'Файлы', 'folder'],
              ['settings', 'Настройки', 'settings'],
            ] as const
          ).map(([key, label, icon]) => (
            <a
              key={key}
              href={`#${key}`}
              aria-current={route === key ? 'page' : undefined}
              className={route === key ? 'active' : ''}
            >
              <Icon name={icon} />
              <span>{label}</span>
            </a>
          ))}
        </nav>
        <div className="side-bottom">
          <div className="private-note">
            <span className="status-dot" /> Личное пространство
          </div>
          <button className="logout" onClick={logout}>
            <Icon name="logout" /> Выйти
          </button>
        </div>
      </aside>
      <main className="main">
        <header className="topbar">
          <div>
            <span className="top-context">ВАШЕ ПРОСТРАНСТВО</span>
            <span className="top-title">
              {route === 'home' ? 'Обзор' : route === 'files' ? 'Файлы' : 'Настройки'}
            </span>
          </div>
          <div className="top-right">
            <span className="secure-label">
              <span className="status-dot" /> Личное облако
            </span>
            <button className="icon-btn mobile-logout" onClick={logout} aria-label="Выйти">
              <Icon name="logout" />
            </button>
          </div>
        </header>
        {authNote && (
          <div className="global-error notice error" role="alert">
            {authNote}
            <button onClick={() => setAuthNote('')} aria-label="Закрыть">
              <Icon name="close" size={16} />
            </button>
          </div>
        )}
        {route === 'home' && system && <Dashboard system={system} recheck={recheck} navigate={navigate} />}
        {route === 'files' && <Files prefs={prefs} setPrefs={setPrefs} />}
        {route === 'settings' && system && (
          <Settings prefs={prefs} setPrefs={setPrefs} system={system} logout={logout} />
        )}
      </main>
      <nav className="bottom-nav" aria-label="Мобильная навигация">
        {(
          [
            ['home', 'Обзор'],
            ['files', 'Файлы'],
            ['settings', 'Настройки'],
          ] as const
        ).map(([r, label]) => (
          <a
            key={r}
            href={`#${r}`}
            className={route === r ? 'active' : ''}
            aria-current={route === r ? 'page' : undefined}
          >
            <Icon name={r === 'files' ? 'folder' : r} />
            <span>{label}</span>
          </a>
        ))}
      </nav>
    </div>
  );
}
function routeFromHash(): Route {
  const r = location.hash.slice(1).split('?')[0];
  return r === 'files' || r === 'settings' ? r : 'home';
}
function Login({ note, onLogin }: { note: string; onLogin: (u: string, p: string) => Promise<void> }) {
  const [username, setUsername] = useState(''),
    [password, setPassword] = useState(''),
    [error, setError] = useState(''),
    [busy, setBusy] = useState(false);
  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError('');
    try {
      await onLogin(username, password);
    } catch (err) {
      setError(message(err));
    } finally {
      setBusy(false);
    }
  };
  return (
    <div className="login-page">
      <div className="login-glow" />
      <div className="login-wrap">
        <div className="login-brand">
          <span className="brand-mark">
            <Icon name="cloud" size={25} />
          </span>{' '}
          QW<span>Cloud</span>
        </div>
        <div className="login-card">
          <div className="eyebrow">ВАШЕ ЛИЧНОЕ ПРОСТРАНСТВО</div>
          <h1>С возвращением</h1>
          <p className="muted">Войдите, чтобы получить доступ к своему облаку.</p>
          <form onSubmit={submit}>
            <label>
              Логин
              <input
                autoComplete="username"
                required
                value={username}
                onChange={(e) => setUsername(e.target.value)}
                placeholder="Ваш логин"
              />
            </label>
            <label>
              Пароль
              <input
                type="password"
                autoComplete="current-password"
                required
                value={password}
                onChange={(e) => setPassword(e.target.value)}
                placeholder="Ваш пароль"
              />
            </label>
            {(error || note) && (
              <div className="notice" role="alert">
                {error || note}
              </div>
            )}
            <button className="button primary login-submit" disabled={busy}>
              {busy ? 'Входим…' : 'Войти'} <Icon name="arrow" />
            </button>
          </form>
        </div>
        <p className="login-footer">Ваши файлы. Ваше пространство.</p>
      </div>
    </div>
  );
}
function Dashboard({
  system,
  recheck,
  navigate,
}: {
  system: SystemInfo;
  recheck: (force?: boolean) => Promise<void>;
  navigate: (r: Route) => void;
}) {
  const [health, setHealth] = useState<'loading' | 'ok' | 'error'>('loading'),
    [error, setError] = useState(''),
    [loading, setLoading] = useState(false);
  const refresh = useCallback(async () => {
    setLoading(true);
    setError('');
    setHealth('loading');
    const results = await Promise.allSettled([api.health(), recheck(true)]);
    if (results[0].status === 'fulfilled') setHealth('ok');
    else {
      setHealth('error');
      setError(message(results[0].reason));
    }
    setLoading(false);
  }, [recheck]);
  useEffect(() => {
    void refresh();
  }, [refresh]);
  const storage = system.storage,
    pct = storage.total_bytes
      ? Math.min(100, Math.max(0, (storage.used_bytes / storage.total_bytes) * 100))
      : 0;
  return (
    <div className="page">
      <div className="page-heading">
        <div>
          <div className="eyebrow">ПАНЕЛЬ УПРАВЛЕНИЯ</div>
          <h1>
            Ваше облако <span className="accent">под контролем.</span>
          </h1>
          <p>Всё важное о вашем пространстве в одном месте.</p>
        </div>
        <button className="button subtle" onClick={refresh} disabled={loading}>
          <Icon name="refresh" size={17} /> Обновить
        </button>
      </div>
      {error && (
        <div className="notice error" role="alert">
          {error}
        </div>
      )}
      <div className="dashboard-grid">
        <section className="card storage-card">
          <div className="card-head">
            <div>
              <div className="eyebrow">ХРАНИЛИЩЕ</div>
              <h2>Место на диске</h2>
            </div>
            <span className="tile-icon">
              <Icon name="disk" />
            </span>
          </div>
          <div className="storage-value">
            {bytes(storage.used_bytes)} <span>/ {bytes(storage.total_bytes)}</span>
          </div>
          <div
            className="progress-track"
            role="progressbar"
            aria-label="Занято на диске"
            aria-valuenow={Math.round(pct)}
            aria-valuemin={0}
            aria-valuemax={100}
          >
            <div style={{ width: `${pct}%` }} />
          </div>
          <div className="storage-legend">
            <span>
              <i className="legend-dot" /> Занято {Math.round(pct)}%
            </span>
            <span>Свободно {bytes(storage.free_bytes)}</span>
          </div>
        </section>
        <section className="card status-card">
          <div className="card-head">
            <div>
              <div className="eyebrow">СОСТОЯНИЕ</div>
              <h2>Сервер</h2>
            </div>
            <span className="tile-icon">
              <Icon name="cloud" />
            </span>
          </div>
          <div className="server-state">
            <span className={`big-dot ${health}`} />
            <div>
              <strong>
                {health === 'loading' ? 'Проверяем…' : health === 'ok' ? 'Работает' : 'Недоступен'}
              </strong>
              <small>Состояние процесса</small>
            </div>
          </div>
          <div className="data-row">
            <span>Система</span>
            <strong>{system.server.os}</strong>
          </div>
          <div className="data-row">
            <span>Архитектура</span>
            <strong>{system.server.architecture}</strong>
          </div>
        </section>
        <section className="card shortcut">
          <div>
            <div className="eyebrow">ВАШИ ДАННЫЕ</div>
            <h2>Всё на своём месте</h2>
            <p>Просматривайте, загружайте и упорядочивайте файлы в личном хранилище.</p>
            <button className="button primary" onClick={() => navigate('files')}>
              Открыть файлы <Icon name="arrow" size={18} />
            </button>
          </div>
          <div className="shortcut-art">
            <Icon name="folder" size={64} />
          </div>
        </section>
      </div>
      <div className="footnote">
        QWCLOUD <span>·</span> ВАШЕ ЛИЧНОЕ ОБЛАКО
      </div>
    </div>
  );
}
function Settings({
  prefs,
  setPrefs,
  system,
  logout,
}: {
  prefs: Prefs;
  setPrefs: React.Dispatch<React.SetStateAction<Prefs>>;
  system: SystemInfo;
  logout: () => void;
}) {
  return (
    <div className="page">
      <div className="page-heading">
        <div>
          <div className="eyebrow">ПЕРСОНАЛИЗАЦИЯ</div>
          <h1>Настройки</h1>
          <p>Настройте пространство под себя.</p>
        </div>
      </div>
      <section className="card settings-card">
        <div className="card-head">
          <div>
            <h2>Внешний вид файлов</h2>
            <p className="muted">Настройки сохраняются только в этом браузере.</p>
          </div>
          <span className="tile-icon">
            <Icon name="settings" />
          </span>
        </div>
        <div className="setting-row">
          <div>
            <strong>Вид по умолчанию</strong>
            <small>Как отображаются файлы и папки</small>
          </div>
          <div className="segmented">
            <button
              className={prefs.view === 'list' ? 'selected' : ''}
              onClick={() => setPrefs((p) => ({ ...p, view: 'list' }))}
              aria-pressed={prefs.view === 'list'}
            >
              <Icon name="list" size={17} /> Список
            </button>
            <button
              className={prefs.view === 'grid' ? 'selected' : ''}
              onClick={() => setPrefs((p) => ({ ...p, view: 'grid' }))}
              aria-pressed={prefs.view === 'grid'}
            >
              <Icon name="grid" size={17} /> Сетка
            </button>
          </div>
        </div>
        <div className="setting-row">
          <div>
            <strong>Сортировка</strong>
            <small>Порядок отображения объектов</small>
          </div>
          <select
            aria-label="Сортировка по умолчанию"
            value={prefs.sort}
            onChange={(e) => setPrefs((p) => ({ ...p, sort: e.target.value as Prefs['sort'] }))}
          >
            <option value="name">По имени</option>
            <option value="size">По размеру</option>
            <option value="date">По дате</option>
          </select>
        </div>
        <div className="setting-row">
          <div>
            <strong>Обратный порядок</strong>
            <small>Изменить направление сортировки</small>
          </div>
          <input
            type="checkbox"
            checked={prefs.descending}
            onChange={(e) => setPrefs((p) => ({ ...p, descending: e.target.checked }))}
            aria-label="Обратный порядок"
          />
        </div>
      </section>
      <section className="card settings-card settings-section">
        <div className="card-head">
          <div>
            <h2>Информация о сервере</h2>
            <p className="muted">Данные сервера и файловой системы.</p>
          </div>
          <span className="tile-icon">
            <Icon name="disk" />
          </span>
        </div>
        <div className="metadata">
          <div>
            <span>Сервис</span>
            <strong>{system.server.service}</strong>
          </div>
          <div>
            <span>Система</span>
            <strong>{system.server.os}</strong>
          </div>
          <div>
            <span>Архитектура</span>
            <strong>{system.server.architecture}</strong>
          </div>
          <div>
            <span>Всего</span>
            <strong>{bytes(system.storage.total_bytes)}</strong>
          </div>
          <div>
            <span>Занято</span>
            <strong>{bytes(system.storage.used_bytes)}</strong>
          </div>
          <div>
            <span>Свободно</span>
            <strong>{bytes(system.storage.free_bytes)}</strong>
          </div>
        </div>
      </section>
      <section className="card settings-card settings-section">
        <div className="card-head">
          <div>
            <h2>Сессия</h2>
            <p className="muted">Завершить текущий сеанс на этом устройстве.</p>
          </div>
        </div>
        <button className="button subtle" onClick={logout}>
          <Icon name="logout" size={18} /> Выйти из аккаунта
        </button>
      </section>
    </div>
  );
}
function Files({ prefs, setPrefs }: { prefs: Prefs; setPrefs: React.Dispatch<React.SetStateAction<Prefs>> }) {
  const [path, setPath] = useState(''),
    [query, setQuery] = useState(''),
    [entries, setEntries] = useState<Entry[]>([]),
    [selected, setSelected] = useState<string[]>([]);
  const [loading, setLoading] = useState(true),
    [error, setError] = useState(''),
    [listError, setListError] = useState(''),
    [notice, setNotice] = useState(''),
    [revision, setRevision] = useState(0);
  const [dialog, setDialog] = useState<{ action: Action; entries: Entry[] } | null>(null),
    [menu, setMenu] = useState<string | null>(null);
  const [upload, setUpload] = useState<{ percent: number; count: number } | null>(null),
    [dragging, setDragging] = useState(false);
  const uploadRef = useRef<AbortController | null>(null),
    inputRef = useRef<HTMLInputElement>(null),
    mounted = useRef(true);
  useEffect(() => {
    if (menu === null) return;
    const outside = (e: PointerEvent) => {
      if (e.target instanceof Element && !e.target.closest('.menu-wrap')) setMenu(null);
    };
    const escape = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        document.querySelector<HTMLButtonElement>('.menu-wrap button[aria-expanded=true]')?.focus();
        setMenu(null);
      }
    };
    document.addEventListener('pointerdown', outside);
    document.addEventListener('keydown', escape);
    return () => {
      document.removeEventListener('pointerdown', outside);
      document.removeEventListener('keydown', escape);
    };
  }, [menu]);
  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
      uploadRef.current?.abort();
    };
  }, []);
  useEffect(() => {
    const controller = new AbortController();
    setLoading(true);
    setListError('');
    setSelected([]);
    setMenu(null);
    setEntries([]);
    const timer = window.setTimeout(
      () => {
        (query.trim() ? api.search(path, query.trim(), controller.signal) : api.list(path, controller.signal))
          .then((items) => {
            if (!controller.signal.aborted) {
              setEntries(items);
              setLoading(false);
            }
          })
          .catch((e) => {
            if (!controller.signal.aborted) {
              setListError(message(e));
              setEntries([]);
              setLoading(false);
            }
          });
      },
      query.trim() ? 250 : 0,
    );
    return () => {
      controller.abort();
      window.clearTimeout(timer);
    };
  }, [path, query, revision]);
  const sorted = useMemo(
    () =>
      [...entries].sort((a, b) => {
        const order =
          prefs.sort === 'name'
            ? a.name.localeCompare(b.name, 'ru', { numeric: true, sensitivity: 'base' })
            : prefs.sort === 'size'
              ? a.size - b.size
              : new Date(a.modified).getTime() - new Date(b.modified).getTime();
        return (prefs.descending ? -1 : 1) * (order || a.name.localeCompare(b.name, 'ru'));
      }),
    [entries, prefs.sort, prefs.descending],
  );
  const reload = () => setRevision((v) => v + 1);
  const openPath = (p: string) => {
    setPath(p);
    setQuery('');
    setNotice('');
  };
  const selection = entries.filter((e) => selected.includes(e.path));
  const toggle = (p: string) => setSelected((s) => (s.includes(p) ? s.filter((x) => x !== p) : [...s, p]));
  const uploadFiles = async (files: File[]) => {
    if (!files.length || uploadRef.current || loading || listError) return;
    const controller = new AbortController();
    uploadRef.current = controller;
    setUpload({ percent: 0, count: files.length });
    setError('');
    setNotice('');
    try {
      await api.upload(
        path,
        files,
        (percent) => {
          if (mounted.current && !controller.signal.aborted) setUpload({ percent, count: files.length });
        },
        controller.signal,
      );
      if (mounted.current) {
        setNotice(`Загрузка завершена. Файлов: ${files.length}.`);
        reload();
      }
    } catch (e) {
      if (mounted.current) {
        if (controller.signal.aborted)
          setNotice('Загрузка отменена. Проверьте содержимое папки перед повтором.');
        else setError(message(e));
        reload();
      }
    } finally {
      if (uploadRef.current === controller) uploadRef.current = null;
      if (mounted.current) setUpload(null);
      if (inputRef.current) inputRef.current.value = '';
    }
  };
  const action = (name: Action, items: Entry[]) => {
    setMenu(null);
    setDialog({ action: name, entries: items });
  };
  const download = async (entry: Entry) => {
    setError('');
    try {
      await api.download(entry.path);
    } catch (e) {
      setError(message(e));
    }
  };
  const parts = path ? path.split('/') : [];
  return (
    <div
      className="page files-page"
      onDragOver={(e) => {
        if (e.dataTransfer.types.includes('Files')) {
          e.preventDefault();
          if (!loading && !listError && !upload) setDragging(true);
        }
      }}
      onDragLeave={(e) => {
        if (!e.currentTarget.contains(e.relatedTarget as Node)) setDragging(false);
      }}
      onDrop={(e) => {
        e.preventDefault();
        setDragging(false);
        void uploadFiles(Array.from(e.dataTransfer.files));
      }}
    >
      <div className="page-heading">
        <div>
          <div className="eyebrow">ВАШЕ ХРАНИЛИЩЕ</div>
          <h1>Файлы</h1>
          <p>Все ваши файлы и папки в одном месте.</p>
        </div>
        <div className="heading-actions">
          <button
            className="button subtle"
            disabled={loading || !!listError}
            onClick={() => action('mkdir', [])}
          >
            <Icon name="plus" size={18} /> Новая папка
          </button>
          <button
            className="button primary"
            disabled={loading || !!listError || !!upload}
            onClick={() => inputRef.current?.click()}
          >
            <Icon name="upload" size={18} /> Загрузить
          </button>
          <input
            ref={inputRef}
            type="file"
            multiple
            hidden
            onChange={(e) => void uploadFiles(Array.from(e.target.files || []))}
          />
        </div>
      </div>
      {dragging && <div className="drop-overlay">Отпустите файлы, чтобы загрузить</div>}
      {upload && (
        <div className="upload-panel" role="status">
          <div>
            <strong>Загрузка файлов: {upload.count}</strong>
            <span>{Math.round(upload.percent)}%</span>
          </div>
          <div className="progress-track" role="progressbar" aria-label="Передано"
               aria-valuemin={0} aria-valuemax={100} aria-valuenow={Math.round(upload.percent)}>
            <div style={{ width: `${Math.min(100, Math.max(0, upload.percent))}%` }} />
          </div>
          <button className="text-button" onClick={() => uploadRef.current?.abort()}>
            Отменить загрузку
          </button>
        </div>
      )}
      {error && (
        <div className="notice error" role="alert">
          {error}
          <button onClick={() => setError('')} aria-label="Закрыть">
            <Icon name="close" size={16} />
          </button>
        </div>
      )}
      {notice && (
        <div className="notice" role="status">
          {notice}
          <button onClick={() => setNotice('')} aria-label="Закрыть">
            <Icon name="close" size={16} />
          </button>
        </div>
      )}
      <section className="card file-card">
        <div className="file-toolbar">
          <nav className="breadcrumbs" aria-label="Путь к папке">
            <button onClick={() => openPath('')}>Все файлы</button>
            {parts.map((p, i) => (
              <React.Fragment key={i}>
                <span>/</span>
                <button
                  onClick={() => openPath(parts.slice(0, i + 1).join('/'))}
                  aria-current={i === parts.length - 1 ? 'page' : undefined}
                >
                  {p}
                </button>
              </React.Fragment>
            ))}
          </nav>
          <div className="toolbar-right">
            <label className="search">
              <Icon name="search" size={18} />
              <input
                value={query}
                onChange={(e) => setQuery(e.target.value)}
                placeholder="Поиск файлов"
                aria-label="Поиск файлов в текущей папке"
              />
            </label>
            <select
              value={prefs.sort}
              aria-label="Сортировать"
              onChange={(e) => setPrefs((p) => ({ ...p, sort: e.target.value as Prefs['sort'] }))}
            >
              <option value="name">По имени</option>
              <option value="size">По размеру</option>
              <option value="date">По дате</option>
            </select>
            <button
              className="icon-btn sort-direction"
              onClick={() => setPrefs((p) => ({ ...p, descending: !p.descending }))}
              aria-label={
                prefs.descending ? 'Сортировка по убыванию, изменить' : 'Сортировка по возрастанию, изменить'
              }
              title="Изменить направление сортировки"
            >
              {prefs.descending ? '↓' : '↑'}
            </button>
            <div className="view-switch">
              <button
                className={prefs.view === 'list' ? 'selected' : ''}
                onClick={() => setPrefs((p) => ({ ...p, view: 'list' }))}
                aria-label="Список"
                aria-pressed={prefs.view === 'list'}
              >
                <Icon name="list" size={18} />
              </button>
              <button
                className={prefs.view === 'grid' ? 'selected' : ''}
                onClick={() => setPrefs((p) => ({ ...p, view: 'grid' }))}
                aria-label="Сетка"
                aria-pressed={prefs.view === 'grid'}
              >
                <Icon name="grid" size={18} />
              </button>
            </div>
          </div>
        </div>
        {selection.length > 0 && (
          <div className="selection-bar">
            <span>Выбрано: {selection.length}</span>
            <button onClick={() => action('copy', selection)}>Копировать</button>
            <button onClick={() => action('move', selection)}>Переместить</button>
            <button className="danger-text" onClick={() => action('delete', selection)}>
              Удалить
            </button>
            <button onClick={() => setSelected([])}>Снять выбор</button>
          </div>
        )}
        {loading ? (
          <div className="empty">
            <span className="spinner" /> Загружаем файлы…
          </div>
        ) : listError ? (
          <div className="empty" role="alert">
            <strong>Не удалось загрузить содержимое</strong>
            <span>{listError}</span>
            <button className="text-button" onClick={reload}>
              Повторить
            </button>
          </div>
        ) : !sorted.length ? (
          <div className="empty">
            <span className="empty-icon">
              <Icon name={query ? 'search' : 'folder'} size={30} />
            </span>
            <strong>{query ? 'Ничего не найдено' : 'Здесь пока пусто'}</strong>
            <span>
              {query ? 'Попробуйте изменить поисковый запрос.' : 'Загрузите файлы или создайте папку.'}
            </span>
          </div>
        ) : (
          <>
            <div className="list-header">
              <label>
                <input
                  type="checkbox"
                  checked={selected.length === entries.length && entries.length > 0}
                  onChange={(e) => setSelected(e.target.checked ? entries.map((x) => x.path) : [])}
                  aria-label="Выбрать все"
                />{' '}
                {prefs.view === 'grid' ? 'ВЫБРАТЬ ВСЕ' : 'ИМЯ'}
              </label>
              {prefs.view === 'list' && <><span>РАЗМЕР</span><span>ИЗМЕНЁН</span><span /></>}
            </div>
            <div className={prefs.view === 'grid' ? 'file-grid' : 'file-list'}>
              {sorted.map((entry) => (
                <div
                  key={entry.path}
                  className={`file-item ${selected.includes(entry.path) ? 'is-selected' : ''}`}
                  onContextMenu={(e) => {
                    e.preventDefault();
                    setMenu(entry.path);
                  }}
                >
                  <label className="check">
                    <input
                      type="checkbox"
                      checked={selected.includes(entry.path)}
                      onChange={() => toggle(entry.path)}
                      aria-label={`Выбрать ${entry.name}`}
                    />
                  </label>
                  <button
                    className="file-name"
                    onClick={() =>
                      entry.type === 'directory' ? openPath(entry.path) : action('meta', [entry])
                    }
                  >
                    <span className={`file-icon ${entry.type}`}>
                      <Icon name={entry.type === 'directory' ? 'folder' : 'file'} />
                    </span>
                    <span>
                      <strong>{entry.name}</strong>
                      {query && <small>{entry.path}</small>}
                    </span>
                  </button>
                  <span className="file-size">{entry.type === 'directory' ? '—' : bytes(entry.size)}</span>
                  <span className="file-date">{date(entry.modified)}</span>
                  <div className="menu-wrap">
                    <button
                      className="icon-btn"
                      aria-label={`Действия: ${entry.name}`}
                      aria-expanded={menu === entry.path}
                      onClick={() => setMenu(menu === entry.path ? null : entry.path)}
                    >
                      <Icon name="more" />
                    </button>
                    {menu === entry.path && (
                      <div className="context-menu">
                        {entry.type === 'file' && (
                          <button
                            onClick={() => {
                              setMenu(null);
                              void download(entry);
                            }}
                          >
                            Скачать
                          </button>
                        )}
                        <button onClick={() => action('meta', [entry])}>Сведения</button>
                        <button onClick={() => action('rename', [entry])}>Переименовать</button>
                        <button onClick={() => action('copy', [entry])}>Копировать</button>
                        <button onClick={() => action('move', [entry])}>Переместить</button>
                        <button className="danger-text" onClick={() => action('delete', [entry])}>
                          Удалить
                        </button>
                        <button onClick={() => setMenu(null)}>Закрыть</button>
                      </div>
                    )}
                  </div>
                </div>
              ))}
            </div>
          </>
        )}
        <div className="file-footer">
          {loading ? 'Загрузка…' : listError ? 'Содержимое недоступно' : `Объектов: ${entries.length}`}
          {query && !listError && ' · поиск в текущей папке и вложенных папках'}
        </div>
      </section>
      {dialog && (
        <FileDialog
          key={`${dialog.action}-${dialog.entries.map((e) => e.path).join('|')}`}
          dialog={dialog}
          path={path}
          onClose={() => setDialog(null)}
          onDone={(text) => {
            setDialog(null);
            setNotice(text);
            reload();
          }}
        />
      )}
    </div>
  );
}
function FileDialog({
  dialog,
  path,
  onClose,
  onDone,
}: {
  dialog: { action: Action; entries: Entry[] };
  path: string;
  onClose: () => void;
  onDone: (s: string) => void;
}) {
  const { action, entries } = dialog,
    item = entries[0];
  const [value, setValue] = useState(action === 'rename' ? item?.name || '' : ''),
    [busy, setBusy] = useState(false),
    [error, setError] = useState(''),
    [meta, setMeta] = useState<Entry | null>(null);
  const panel = useRef<HTMLDivElement>(null);
  const busyRef = useRef(busy),
    closeRef = useRef(onClose);
  busyRef.current = busy;
  closeRef.current = onClose;
  useEffect(() => {
    const previous = document.activeElement as HTMLElement | null;
    if (!panel.current?.contains(document.activeElement)) panel.current?.focus();
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape' && !busyRef.current) closeRef.current();
      if (e.key === 'Tab' && panel.current) {
        const nodes = Array.from(
          panel.current.querySelectorAll<HTMLElement>(
            'button:not(:disabled), input:not(:disabled), select:not(:disabled), [href]',
          ),
        );
        if (!nodes.length) {
          e.preventDefault();
          return;
        }
        const first = nodes[0],
          last = nodes[nodes.length - 1];
        if (e.shiftKey && (document.activeElement === first || document.activeElement === panel.current)) {
          e.preventDefault();
          last.focus();
        } else if (!e.shiftKey && document.activeElement === last) {
          e.preventDefault();
          first.focus();
        }
      }
    };
    window.addEventListener('keydown', onKey);
    return () => {
      window.removeEventListener('keydown', onKey);
      previous?.focus();
    };
  }, []);
  useEffect(() => {
    let active = true;
    if (action === 'meta')
      api
        .meta(item.path)
        .then((data) => {
          if (active) setMeta(data);
        })
        .catch((e) => {
          if (active) setError(message(e));
        });
    return () => {
      active = false;
    };
  }, [action, item]);
  const titles: Record<Action, string> = {
    mkdir: 'Новая папка',
    rename: 'Переименовать',
    copy: 'Копировать',
    move: 'Переместить',
    delete: 'Удалить объекты?',
    meta: 'Сведения',
  };
  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    setError('');
    if (
      (action === 'mkdir' || action === 'rename') &&
      (!value ||
        value === '.' ||
        value === '..' ||
        value === '.qwc-internal' ||
        /[\/\\\x00-\x1f\x7f]/.test(value) ||
        /^[A-Za-z]:/.test(value) ||
        new TextEncoder().encode(value).length > 255)
    ) {
      setError('Недопустимое имя. Укажите одно имя без разделителей пути и управляющих символов.');
      return;
    }
    setBusy(true);
    try {
      if (action === 'mkdir') await api.mkdir(join(path, value));
      else if (action === 'rename') await api.rename(item.path, value);
      else if (action === 'delete' || action === 'copy' || action === 'move') {
        if (entries.length === 1) {
          if (action === 'delete') await api.remove(item.path);
          else if (action === 'copy') await api.copy(item.path, join(value, item.name));
          else await api.move(item.path, join(value, item.name));
        } else {
          const result = await api.batch(action, entries, value);
          if (result.failed.length) {
            onDone(
              `Выполнено: ${result.succeeded.length}. Не удалось: ${result.failed.map((f) => `${f.path}: ${f.message}`).join('; ')}`,
            );
            return;
          }
        }
      }
      onDone(
        action === 'mkdir'
          ? 'Папка создана.'
          : action === 'delete'
            ? 'Удаление завершено.'
            : action === 'rename'
              ? 'Имя изменено.'
              : 'Операция завершена.',
      );
    } catch (e) {
      setError(message(e));
    } finally {
      setBusy(false);
    }
  };
  return (
    <div
      className="modal-backdrop"
      onMouseDown={(e) => {
        if (e.target === e.currentTarget && !busy) onClose();
      }}
    >
      <div
        className="modal"
        role="dialog"
        aria-modal="true"
        aria-labelledby="dialog-title"
        tabIndex={-1}
        ref={panel}
      >
        <div className="modal-head">
          <h2 id="dialog-title">{titles[action]}</h2>
          <button className="icon-btn" onClick={onClose} disabled={busy} aria-label="Закрыть">
            <Icon name="close" />
          </button>
        </div>
        {action === 'meta' ? (
          <>
            {error ? (
              <div className="notice error" role="alert">
                {error}
              </div>
            ) : !meta ? (
              <div className="empty">
                <span className="spinner" /> Загружаем сведения…
              </div>
            ) : (
              <div className="metadata">
                <div>
                  <span>Имя</span>
                  <strong>{meta.name}</strong>
                </div>
                <div>
                  <span>Путь</span>
                  <strong>{meta.path}</strong>
                </div>
                <div>
                  <span>Тип</span>
                  <strong>{meta.type === 'directory' ? 'Папка' : 'Файл'}</strong>
                </div>
                <div>
                  <span>Размер</span>
                  <strong>{meta.type === 'directory' ? '—' : bytes(meta.size)}</strong>
                </div>
                <div>
                  <span>Изменён</span>
                  <strong>{date(meta.modified)}</strong>
                </div>
              </div>
            )}
            <div className="modal-actions">
              <button className="button subtle" onClick={onClose}>
                Закрыть
              </button>
            </div>
          </>
        ) : (
          <form onSubmit={submit}>
            {action === 'delete' ? (
              <p className="modal-description">
                Будет удалено объектов: <strong>{entries.length}</strong>. Папки удаляются вместе с
                содержимым. Корзины нет, это действие нельзя отменить.
              </p>
            ) : action === 'copy' || action === 'move' ? (
              <>
                <p className="modal-description">
                  Объектов: {entries.length}. Укажите существующую папку назначения относительно корня.
                </p>
                <label>
                  Папка назначения
                  <input
                    value={value}
                    onChange={(e) => setValue(e.target.value)}
                    placeholder="Пустое поле — корень"
                    autoFocus
                  />
                  <small>Например: Документы/Архив. Имя объекта сохранится.</small>
                </label>
              </>
            ) : (
              <label>
                {action === 'mkdir' ? 'Имя папки' : 'Новое имя'}
                <input value={value} onChange={(e) => setValue(e.target.value)} required autoFocus />
              </label>
            )}
            {error && (
              <div className="notice error" role="alert">
                {error}
              </div>
            )}
            <div className="modal-actions">
              <button type="button" className="button subtle" disabled={busy} onClick={onClose}>
                Отмена
              </button>
              <button
                className={`button ${action === 'delete' ? 'danger' : 'primary'}`}
                disabled={busy || ((action === 'mkdir' || action === 'rename') && !value)}
              >
                {busy
                  ? 'Выполняем…'
                  : action === 'delete'
                    ? 'Удалить'
                    : action === 'mkdir'
                      ? 'Создать'
                      : action === 'rename'
                        ? 'Сохранить'
                        : action === 'copy'
                          ? 'Копировать'
                          : 'Переместить'}
              </button>
            </div>
          </form>
        )}
      </div>
    </div>
  );
}

createRoot(document.getElementById('root')!).render(<App />);
