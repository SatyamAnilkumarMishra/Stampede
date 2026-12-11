// Token & current user state stored in memory + sessionStorage only.
const TOKEN_KEY = "stampede_token";
const USER_KEY = "stampede_user";

let memToken = sessionStorage.getItem(TOKEN_KEY) || null;
let memUser = null;
try {
  const raw = sessionStorage.getItem(USER_KEY);
  memUser = raw ? JSON.parse(raw) : null;
} catch {
  memUser = null;
}

export function getToken() {
  return memToken;
}

export function getUser() {
  return memUser;
}

export function setAuth(token, user) {
  memToken = token;
  memUser = user;
  if (token) {
    sessionStorage.setItem(TOKEN_KEY, token);
  } else {
    sessionStorage.removeItem(TOKEN_KEY);
  }
  if (user) {
    sessionStorage.setItem(USER_KEY, JSON.stringify(user));
  } else {
    sessionStorage.removeItem(USER_KEY);
  }
}

export function clearAuth() {
  setAuth(null, null);
}
