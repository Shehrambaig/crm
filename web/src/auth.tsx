import { useEffect, useState } from "react";
import { API_BASE, fetchMe, type User } from "./api";
import logo360 from "./assets/360-logo.webp";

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
    <div className="relative grid h-full place-items-center overflow-hidden bg-canvas">
      {/* Ambient washes in the logo's palette give the glass something to frost. */}
      <div aria-hidden className="pointer-events-none absolute inset-0">
        <div className="login-drift absolute -left-[22%] -top-[28%] h-[48vmax] w-[48vmax] rounded-full bg-white/60 blur-[110px]" />
        <div
          className="login-drift absolute left-[24%] top-[34%] h-[38vmax] w-[38vmax] rounded-full bg-indigo-300/50 blur-[110px]"
          style={{ animationDelay: "-20s" }}
        />
        <div className="login-drift login-drift--slow absolute -bottom-[24%] right-[4%] h-[46vmax] w-[46vmax] rounded-full bg-emerald-300/50 blur-[120px]" />
        <div
          className="login-drift absolute right-[22%] top-[6%] h-[24vmax] w-[24vmax] rounded-full bg-violet-300/40 blur-[100px]"
          style={{ animationDelay: "-8s" }}
        />
      </div>

      <div className="login-rise relative w-[min(400px,calc(100vw-48px))] rounded-[32px] border border-white/50 bg-gradient-to-b from-white/45 to-white/20 p-10 text-center shadow-[0_20px_60px_-20px_rgba(60,60,120,0.35),inset_0_1px_0_rgba(255,255,255,0.6)] backdrop-blur-xl">
        <img
          src={logo360}
          alt="360 Home Offers"
          draggable={false}
          className="login-rise mx-auto h-24 w-auto select-none"
          style={{ animationDelay: "0.08s" }}
        />
        {error && (
          <p className="mt-6 rounded-2xl bg-red-50/80 px-3 py-2 text-xs font-semibold text-red-600">
            Sign-in failed — please try again.
          </p>
        )}
        <a
          href={`${API_BASE}/api/auth/login`}
          className="login-rise mt-8 flex h-12 items-center justify-center rounded-full bg-gray-900 text-sm font-semibold text-white shadow-[0_10px_24px_-8px_rgba(16,24,40,0.55)] transition-[background-color,transform] hover:bg-black active:scale-[0.98]"
          style={{ animationDelay: "0.16s" }}
        >
          Sign in with Podio
        </a>
      </div>
    </div>
  );
}
