import type { Metadata } from "next";
import "./globals.css";

export const metadata: Metadata = {
  title: "小栗 · 电商智能客服 Agent",
  description: "Supervisor + 专家 Agent + 校验节点 + 写操作人工确认门",
};

export default function RootLayout({
  children,
}: Readonly<{ children: React.ReactNode }>) {
  return (
    <html lang="zh-CN">
      <body>{children}</body>
    </html>
  );
}
