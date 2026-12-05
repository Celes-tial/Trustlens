import "./globals.css";

export const metadata = {
  title: "TrustLens",
  description: "Understand the independent evidence behind a claim.",
};

export default function RootLayout({ children }) {
  return (
    <html lang="en">
      <body className="min-h-screen">{children}</body>
    </html>
  );
}
