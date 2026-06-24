import { useEffect, useState } from "react";
import { API_BASE, fetchMe, type User } from "./api";

export function useAuth() {
  const [user, setUser] = useState<User | null>(null);
  const [loading, setLoading] = useState(true);
  useEffect(() => {
    let alive = true;
    fetchMe().then((u) => {
      if (alive) {
        setUser(u);
        setLoading(false);
      }
    });
    return () => {
      alive = false;
    };
  }, []);
  return { user, loading };
}

export function Login({ error }: { error?: boolean }) {
  return (
    <div className="grid h-full place-items-center bg-gray-50">
      <div className="w-[360px] rounded-2xl border border-gray-200 bg-white p-8 text-center shadow-sm">
        <div className="mb-5 flex items-center justify-center gap-1.5">
          <span className="font-mono text-2xl font-bold text-gray-900">360</span>
          <span className="text-[9px] font-semibold uppercase leading-tight text-gray-400">
            Home
            <br />
            Offers
          </span>
        </div>
        <h1 className="text-lg font-semibold text-gray-900">Acquisitions Desk</h1>
        <p className="mt-1 text-sm text-gray-500">Sign in to access the dialer.</p>
        {error && (
          <p className="mt-4 rounded-lg bg-red-50 px-3 py-2 text-xs text-red-600">
            Sign-in failed — please try again.
          </p>
        )}
        <a
          href={`${API_BASE}/api/auth/login`}
          className="mt-6 block rounded-lg bg-blue-600 px-4 py-2.5 text-sm font-semibold text-white transition-colors hover:bg-blue-700"
        >
          Sign in with Podio
        </a>
        <p className="mt-4 text-[11px] text-gray-400">Uses your Podio account — no separate password.</p>
      </div>
    </div>
  );
}
