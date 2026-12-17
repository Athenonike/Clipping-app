import type { Metadata } from "next";
import "./globals.css";

export const metadata: Metadata = {
  title: "Clipping",
  description: "One upload, many distinct creator-made variations.",
};

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en">
      <body className="min-h-screen">{children}</body>
    </html>
  );
}
