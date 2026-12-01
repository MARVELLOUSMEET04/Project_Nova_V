import { getApp, getApps, initializeApp } from "@firebase/app";
import {
  getAuth,
  onAuthStateChanged,
  signInAnonymously,
  signOut,
} from "@firebase/auth";

const config = {
  apiKey: import.meta.env.VITE_FIREBASE_API_KEY,
  authDomain: import.meta.env.VITE_FIREBASE_AUTH_DOMAIN,
  projectId: import.meta.env.VITE_FIREBASE_PROJECT_ID,
  appId: import.meta.env.VITE_FIREBASE_APP_ID,
};

export const firebaseConfigured = Object.values(config).every(Boolean);
export const auth = firebaseConfigured
  ? getAuth(getApps().length ? getApp() : initializeApp(config))
  : null;

export { onAuthStateChanged, signOut };

export function startAnonymousSession() {
  if (!auth) throw new Error("Firebase authentication is not configured for this build.");
  return signInAnonymously(auth);
}
