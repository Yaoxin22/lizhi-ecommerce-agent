"use client";

import { useEffect, useState } from "react";
import { useRouter } from "next/navigation";
import { api } from "@/lib/sse";

export default function LoginPage() {
  const router = useRouter();
  const [userId, setUserId] = useState("");
  const [password, setPassword] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  // 已登录就别停在登录页
  useEffect(() => {
    api
      .me()
      .then((m) => {
        if (m.user) router.replace("/");
      })
      .catch(() => {});
  }, [router]);

  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (busy) return;
    setBusy(true);
    setError(null);
    try {
      await api.login(userId.trim(), password);
      router.replace("/");
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="flex min-h-screen items-center justify-center bg-[#f7f7f5] px-4 text-stone-900">
      <div className="w-full max-w-sm rounded-xl border border-stone-200 bg-white p-6 shadow-sm">
        <div className="flex items-center gap-2">
          <span className="text-2xl">🌰</span>
          <div>
            <div className="text-sm font-semibold">小栗 · 智能客服</div>
            <div className="text-[11px] text-stone-400">栗子衣橱</div>
          </div>
        </div>

        <form className="mt-5 space-y-3" onSubmit={submit}>
          <div>
            <label className="block text-xs text-stone-500">账号</label>
            <input
              value={userId}
              onChange={(e) => setUserId(e.target.value)}
              autoComplete="username"
              placeholder="例如 u_lily"
              className="mt-1 w-full rounded-lg border border-stone-300 px-3 py-2 text-sm outline-none transition focus:border-stone-500"
            />
          </div>
          <div>
            <label className="block text-xs text-stone-500">密码</label>
            <input
              type="password"
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              autoComplete="current-password"
              placeholder="请输入密码"
              className="mt-1 w-full rounded-lg border border-stone-300 px-3 py-2 text-sm outline-none transition focus:border-stone-500"
            />
          </div>

          {error && (
            <div className="rounded bg-rose-50 px-2.5 py-2 text-xs text-rose-700">
              {error}
            </div>
          )}

          <button
            type="submit"
            disabled={busy || !userId.trim() || !password}
            className="w-full rounded-lg bg-stone-900 px-4 py-2 text-sm font-medium text-white transition hover:bg-stone-700 disabled:cursor-not-allowed disabled:opacity-40"
          >
            {busy ? "登录中…" : "登录"}
          </button>
        </form>

        <div className="mt-4 border-t border-stone-100 pt-3 text-[11px] leading-relaxed text-stone-400">
          演示账号：<span className="font-mono">u_lily</span>（李莉）、
          <span className="font-mono">u_chen</span>（陈默）、
          <span className="font-mono">u_new</span>（王一诺）。
          <br />
          密码见项目 README（三个演示账号共用一个密码）。
        </div>
      </div>
    </div>
  );
}
