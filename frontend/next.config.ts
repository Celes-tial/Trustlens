import type { NextConfig } from "next";

const nextConfig: NextConfig = {
  reactStrictMode: true,
  // No rewrites/proxies to the backend yet: lib/api.ts talks to
  // NEXT_PUBLIC_API_BASE_URL directly once NEXT_PUBLIC_USE_MOCKS=false.
};

export default nextConfig;
