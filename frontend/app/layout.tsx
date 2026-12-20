import type { Metadata } from "next";
import "./globals.css";

export const metadata: Metadata = {
  title: "hireRin",
  description:
    "Thoughtful voice interviews. Clear criteria. Evidence you can review.",
};
export default function RootLayout({
  children,
}: Readonly<{ children: React.ReactNode }>) {
  return (
    <html lang="en">
      <body>
        <a href="#main" className="skip">
          Skip to content
        </a>
        {children}
      </body>
    </html>
  );
}
