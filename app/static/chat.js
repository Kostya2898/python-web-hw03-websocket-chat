const TOKEN_KEY = "chat_token";

const state = {
    token: null,
    user: null,
    socket: null,
    refreshTimer: null,
    reconnectTimer: null,
    reconnectAttempts: 0,
    stopped: false,
};

const $ = (selector) => document.querySelector(selector);

const authSection = $("#auth");
const chatSection = $("#chat");
const authError = $("#auth-error");
const messagesList = $("#messages");
const usersList = $("#users-list");
const statusLabel = $("#status");
const reconnectButton = $("#reconnect");

const ROLE_NAMES = { user: "user", moderator: "модератор", admin: "адмін" };

function tokenPayload(token) {
    try {
        const part = token.split(".")[1].replace(/-/g, "+").replace(/_/g, "/");
        return JSON.parse(atob(part));
    } catch {
        return null;
    }
}

function secondsUntilExpiry(token) {
    const payload = tokenPayload(token);
    if (!payload || !payload.exp) return 0;
    return Math.floor(payload.exp - Date.now() / 1000);
}

function showAuth(message = "") {
    chatSection.classList.add("hidden");
    authSection.classList.remove("hidden");
    authError.textContent = message;
}

function showChat() {
    authSection.classList.add("hidden");
    chatSection.classList.remove("hidden");
    renderMe();
    $("#message-input").focus();
}

function renderMe() {
    $("#me-name").textContent = state.user.display_name;
    const badge = $("#me-role");
    badge.textContent = ROLE_NAMES[state.user.role] || state.user.role;
    badge.className = `badge ${state.user.role}`;
}

function setStatus(kind, text) {
    statusLabel.className = `status ${kind}`;
    statusLabel.textContent = text;
}

function formatTime(iso) {
    return new Date(iso).toLocaleTimeString("uk-UA", { hour: "2-digit", minute: "2-digit" });
}

function addMessage(message) {
    const item = document.createElement("li");
    item.classList.add("message");

    if (message.type === "message") {
        const mine = state.user && message.user.id === state.user.id;
        if (mine) item.classList.add("mine");
        const meta = document.createElement("div");
        meta.className = "meta";
        const role = message.user.role !== "user" ? ` · ${ROLE_NAMES[message.user.role]}` : "";
        meta.textContent = `${message.user.display_name}${role} · ${formatTime(message.time)}`;
        const text = document.createElement("div");
        text.textContent = message.text;
        item.append(meta, text);
    } else {
        item.classList.add(message.type === "error" ? "error" : "system");
        item.textContent = message.text;
    }

    messagesList.append(item);
    messagesList.scrollTop = messagesList.scrollHeight;
}

function addSystem(text) {
    addMessage({ type: "system", text });
}

function renderUsers(users) {
    usersList.replaceChildren();
    $("#users-count").textContent = users.length;
    for (const user of users) {
        const item = document.createElement("li");
        const name = document.createElement("span");
        name.textContent = user.display_name;
        const nick = document.createElement("span");
        nick.className = "nick";
        nick.textContent = ` @${user.username}`;
        item.append(name, nick);
        if (user.role !== "user") {
            const badge = document.createElement("span");
            badge.className = `badge ${user.role}`;
            badge.textContent = ROLE_NAMES[user.role];
            item.append(badge);
        }
        usersList.append(item);
    }
}

function handleServerMessage(event) {
    const message = JSON.parse(event.data);
    if (message.type === "welcome") {
        state.user = message.user;
        renderMe();
        renderUsers(message.users);
        return;
    }
    if (message.type === "users") {
        renderUsers(message.users);
        const me = message.users.find((u) => u.id === state.user.id);
        if (me && me.role !== state.user.role) {
            state.user.role = me.role;
            renderMe();
        }
        return;
    }
    addMessage(message);
}

function connect() {
    clearTimeout(state.reconnectTimer);
    reconnectButton.classList.add("hidden");
    state.stopped = false;
    setStatus("connecting", "підключення…");

    const protocol = location.protocol === "https:" ? "wss" : "ws";
    const url = `${protocol}://${location.host}/ws?token=${encodeURIComponent(state.token)}`;
    const socket = new WebSocket(url);
    state.socket = socket;

    socket.addEventListener("open", () => {
        if (socket !== state.socket) return;
        state.reconnectAttempts = 0;
        setStatus("online", "онлайн");
    });

    socket.addEventListener("message", (event) => {
        if (socket === state.socket) handleServerMessage(event);
    });

    socket.addEventListener("close", (event) => {
        if (socket !== state.socket) return;
        handleClose(event);
    });
}

function handleClose(event) {
    setStatus("offline", "офлайн");

    if (event.code === 1008) {
        logout("Токен недійсний або прострочений. Увійдіть знову.");
        return;
    }
    if (event.code === 4003) {
        logout("Ваш акаунт заблоковано модератором.");
        return;
    }
    if (event.code === 4000) {
        addMessage({ type: "error", text: "Вас вигнали з чату." });
        reconnectButton.classList.remove("hidden");
        return;
    }
    if (state.stopped) return;

    const delay = Math.min(1000 * 2 ** state.reconnectAttempts, 15000);
    state.reconnectAttempts += 1;
    addSystem(`З'єднання втрачено, нова спроба через ${Math.round(delay / 1000)} с`);
    state.reconnectTimer = setTimeout(connect, delay);
}

function saveSession(data) {
    state.token = data.access_token;
    state.user = data.user;
    sessionStorage.setItem(TOKEN_KEY, state.token);
    scheduleRefresh(data.expires_in);
}

function scheduleRefresh(expiresIn) {
    clearTimeout(state.refreshTimer);
    const delay = Math.max(expiresIn - 60, 5) * 1000;
    state.refreshTimer = setTimeout(refreshToken, delay);
}

async function refreshToken() {
    try {
        const response = await fetch("/api/auth/refresh", {
            method: "POST",
            headers: { Authorization: `Bearer ${state.token}` },
        });
        if (!response.ok) throw new Error();
        saveSession(await response.json());
        connect();
    } catch {
        logout("Сесія закінчилась. Увійдіть знову.");
    }
}

async function login(username, password) {
    const response = await fetch("/api/auth/login", {
        method: "POST",
        body: new URLSearchParams({ username, password }),
    });
    const data = await response.json();
    if (!response.ok) throw new Error(data.detail || "Не вдалося увійти");
    saveSession(data);
    messagesList.replaceChildren();
    showChat();
    connect();
}

async function register(form) {
    const body = Object.fromEntries(new FormData(form));
    const response = await fetch("/api/auth/register", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
    });
    const data = await response.json();
    if (!response.ok) {
        const detail = Array.isArray(data.detail) ? data.detail.map((d) => d.msg).join("; ") : data.detail;
        throw new Error(detail || "Не вдалося зареєструватися");
    }
    await login(body.username, body.password);
}

function logout(message = "") {
    state.stopped = true;
    clearTimeout(state.refreshTimer);
    clearTimeout(state.reconnectTimer);
    const socket = state.socket;
    state.socket = null;
    if (socket && socket.readyState <= WebSocket.OPEN) socket.close(1000, "logout");
    state.token = null;
    state.user = null;
    sessionStorage.removeItem(TOKEN_KEY);
    showAuth(message);
}

async function restoreSession() {
    const token = sessionStorage.getItem(TOKEN_KEY);
    if (!token || secondsUntilExpiry(token) <= 5) return;
    const response = await fetch("/api/users/me", { headers: { Authorization: `Bearer ${token}` } });
    if (!response.ok) {
        sessionStorage.removeItem(TOKEN_KEY);
        return;
    }
    state.token = token;
    state.user = await response.json();
    scheduleRefresh(secondsUntilExpiry(token));
    showChat();
    connect();
}

document.querySelectorAll(".tab").forEach((tab) => {
    tab.addEventListener("click", () => {
        document.querySelectorAll(".tab").forEach((t) => t.classList.toggle("active", t === tab));
        $("#login-form").classList.toggle("hidden", tab.dataset.tab !== "login");
        $("#register-form").classList.toggle("hidden", tab.dataset.tab !== "register");
        authError.textContent = "";
    });
});

$("#login-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const form = event.target;
    authError.textContent = "";
    try {
        await login(form.username.value.trim(), form.password.value);
        form.reset();
    } catch (error) {
        authError.textContent = error.message;
    }
});

$("#register-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    authError.textContent = "";
    try {
        await register(event.target);
        event.target.reset();
    } catch (error) {
        authError.textContent = error.message;
    }
});

$("#message-form").addEventListener("submit", (event) => {
    event.preventDefault();
    const input = $("#message-input");
    const text = input.value.trim();
    if (!text) return;
    if (!state.socket || state.socket.readyState !== WebSocket.OPEN) {
        addMessage({ type: "error", text: "Немає з'єднання з сервером" });
        return;
    }
    state.socket.send(JSON.stringify({ text }));
    input.value = "";
});

$("#logout").addEventListener("click", () => logout());
reconnectButton.addEventListener("click", connect);

restoreSession();
