export interface Entry {
  name: string;
  path: string;
  type: "file" | "directory";
  size: number;
  modified: string;
}

export interface SystemInfo {
  server: { service: string; os: string; architecture: string };
  storage: { total_bytes: number; used_bytes: number; free_bytes: number };
}

export class ApiError extends Error {
  constructor(public readonly status: number, message: string) {
    super(message);
    this.name = "ApiError";
  }
}

const csrf = { "X-QWC-CSRF": "1" };
const filesUrl = "/api/files";
const networkError = () => new ApiError(0, "Не удалось связаться с сервером.");

const messages: Record<number, string> = {
  400: "Недопустимый путь или параметры операции.",
  403: "Нет доступа к операции.",
  404: "Файл или каталог не найден.",
  409: "Конфликт имён или состояния файлов.",
  413: "Превышено ограничение размера запроса или числа файлов.",
  415: "Неподдерживаемый формат запроса.",
  422: "Некорректные данные запроса.",
  429: "Слишком много запросов. Повторите попытку позже.",
  501: "Файловая система не поддерживает эту операцию.",
  503: "Сервер временно недоступен.",
  507: "Недостаточно места в хранилище.",
};

const details = new Map([
  ["Invalid file name", "Недопустимое имя файла или каталога."],
  ["Cannot modify the storage root", "Корневой каталог нельзя изменить."],
  ["Expected a directory", "Указанный путь не является каталогом."],
  ["Expected a regular file", "Скачивать можно только файлы."],
  ["Destination already exists", "Объект с таким именем уже существует."],
  ["Cannot place a directory inside itself", "Нельзя поместить каталог внутрь самого себя."],
  ["Duplicate file name in upload", "В загрузке есть файлы с одинаковым именем."],
  ["Destination directory changed during upload", "Каталог назначения изменился во время загрузки."],
  ["File changed during operation", "Файл изменился во время операции."],
  ["Too many files in one upload", "За один раз можно загрузить не более 128 файлов."],
  ["File upload limit exceeded", "Один из файлов превышает лимит размера."],
  ["Invalid login request", "Проверьте логин и пароль."],
]);

function responseError(status: number, getBody: () => unknown, protectedEndpoint: boolean): ApiError {
  if (status === 401) {
    if (protectedEndpoint) window.dispatchEvent(new Event("qwc:unauthorized"));
    return new ApiError(status, protectedEndpoint ? "Сеанс истёк. Войдите снова." : "Неверный логин или пароль.");
  }
  if (status === 0) return networkError();
  let detail: unknown;
  try {
    const body = getBody() as { detail?: unknown } | null;
    detail = body?.detail;
  } catch {
    // A proxy can return a non-JSON error. Use a localized fallback.
  }
  return new ApiError(status, (typeof detail === "string" && details.get(detail)) || messages[status] ||
    (status >= 500 ? "Ошибка на сервере." : "Не удалось выполнить запрос."));
}

async function request<T>(url: string, init?: RequestInit, protectedEndpoint = true): Promise<T> {
  let response: Response;
  try {
    response = await fetch(url, { ...init, credentials: "same-origin" });
  } catch (error) {
    if (init?.signal?.aborted || (error instanceof DOMException && error.name === "AbortError")) throw error;
    throw networkError();
  }
  if (!response.ok) {
    // Dispatch 401 before attempting to read a potentially unusable error body.
    let body: unknown;
    if (response.status !== 401) {
      try {
        body = await response.json();
      } catch (error) {
        if (init?.signal?.aborted) throw error;
      }
    }
    throw responseError(response.status, () => body, protectedEndpoint);
  }
  if (response.status === 204) return undefined as T;
  try {
    return await response.json() as T;
  } catch (error) {
    if (init?.signal?.aborted) throw error;
    throw new ApiError(response.status, "Сервер вернул ответ в неожиданном формате.");
  }
}

function post<T>(url: string, body: Record<string, string>, protectedEndpoint = true): Promise<T> {
  return request<T>(url, {
    method: "POST",
    headers: { "Content-Type": "application/json", ...csrf },
    body: JSON.stringify(body),
  }, protectedEndpoint);
}

function fileQuery(endpoint: string, path: string, extra?: Record<string, string>): string {
  return `${filesUrl}${endpoint}?${new URLSearchParams({ path, ...extra })}`;
}

function meta(path: string): Promise<Entry> {
  return request<Entry>(fileQuery("/meta", path));
}

async function download(path: string): Promise<void> {
  const entry = await meta(path);
  if (entry.type !== "file") throw new ApiError(400, "Скачивать можно только файлы.");
  // The browser receives the attachment directly; no JS buffer or Blob holds it.
  const link = document.createElement("a");
  link.href = fileQuery("/download", path);
  link.download = entry.name;
  link.hidden = true;
  document.body.append(link);
  try {
    link.click();
  } finally {
    link.remove();
  }
}

function upload(path: string, files: File[], onProgress: (percent: number) => void, signal: AbortSignal): Promise<void> {
  return new Promise((resolve, reject) => {
    const aborted = () => new DOMException("Загрузка отменена.", "AbortError");
    if (signal.aborted) {
      reject(aborted());
      return;
    }
    const form = new FormData();
    for (const file of files) form.append("file", file);

    const xhr = new XMLHttpRequest();
    const abort = () => xhr.abort();
    const cleanup = () => signal.removeEventListener("abort", abort);
    xhr.open("POST", fileQuery("/upload", path));
    xhr.setRequestHeader("X-QWC-CSRF", csrf["X-QWC-CSRF"]);
    xhr.responseType = "json";
    // XHR sends same-origin cookies without opting in to cross-origin credentials.
    xhr.upload.onprogress = (event) => {
      if (event.lengthComputable && event.total > 0) {
        onProgress(Math.round(100 * event.loaded / event.total));
      }
    };
    xhr.onload = () => {
      cleanup();
      if (xhr.status >= 200 && xhr.status < 300) {
        resolve();
        onProgress(100);
      } else {
        reject(responseError(xhr.status, () => xhr.response, true));
      }
    };
    xhr.onerror = xhr.ontimeout = () => {
      cleanup();
      reject(networkError());
    };
    xhr.onabort = () => {
      cleanup();
      reject(aborted());
    };
    signal.addEventListener("abort", abort, { once: true });
    try {
      xhr.send(form);
    } catch {
      cleanup();
      reject(networkError());
    }
  });
}

type BatchAction = "copy" | "move" | "delete";

async function batch(action: BatchAction, entries: Entry[], destDir: string): Promise<{
  succeeded: string[];
  failed: { path: string; message: string }[];
}> {
  const selected = new Map(entries.map((entry) => [entry.path, entry]));
  const results = new Map<string, string | null>();
  const groups = new Map<string, Entry[]>();
  for (const entry of selected.values()) {
    let root = entry.path;
    if (root && selected.get("")?.type === "directory") root = "";
    else {
      for (let i = entry.path.indexOf("/"); i !== -1; i = entry.path.indexOf("/", i + 1)) {
        const ancestor = entry.path.slice(0, i);
        if (selected.get(ancestor)?.type === "directory") {
          root = ancestor;
          break;
        }
      }
    }
    // A selected ancestor is recursive. Do not copy descendants twice or
    // try to move/delete vanished paths; report its result for every member.
    const group = groups.get(root);
    if (group) group.push(entry);
    else groups.set(root, [entry]);
  }

  let expired = false;
  for (const [path, group] of groups) {
    let message: string | null = null;
    if (expired) message = "Операция пропущена: сеанс истёк.";
    else {
      const { name } = selected.get(path)!;
      const destination = destDir ? `${destDir}/${name}` : name;
      try {
        if (action === "delete") await api.remove(path);
        else await api[action](path, destination);
      } catch (error) {
        expired = error instanceof ApiError && error.status === 401;
        message = error instanceof ApiError ? error.message : "Не удалось выполнить операцию.";
      }
    }
    for (const entry of group) results.set(entry.path, message);
  }
  const succeeded: string[] = [];
  const failed: { path: string; message: string }[] = [];
  for (const path of selected.keys()) {
    const message = results.get(path);
    if (message) failed.push({ path, message });
    else succeeded.push(path);
  }
  return { succeeded, failed };
}

export const api = {
  async login(username: string, password: string): Promise<void> {
    await post("/api/auth/login", { username, password }, false);
  },
  logout: () => post<void>("/api/auth/logout", {}),
  health: () => request<{ status: "ok" }>("/api/health", undefined, false),
  system: () => request<SystemInfo>("/api/system"),
  async list(path: string, signal?: AbortSignal): Promise<Entry[]> {
    return (await request<{ items: Entry[] }>(fileQuery("", path), { signal })).items;
  },
  async search(path: string, q: string, signal?: AbortSignal): Promise<Entry[]> {
    return (await request<{ items: Entry[] }>(fileQuery("/search", path, { q }), { signal })).items;
  },
  meta,
  mkdir: (path: string) => post<Entry>(`${filesUrl}/mkdir`, { path }),
  rename: (path: string, name: string) => post<Entry>(`${filesUrl}/rename`, { path, name }),
  move: (path: string, destination: string) => post<Entry>(`${filesUrl}/move`, { path, destination }),
  copy: (path: string, destination: string) => post<Entry>(`${filesUrl}/copy`, { path, destination }),
  remove: (path: string) => request<void>(fileQuery("", path), { method: "DELETE", headers: csrf }),
  download,
  upload,
  batch,
};
