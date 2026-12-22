import { fileURLToPath } from 'node:url';
import { FEEDBACK_REDIRECTS } from './lib/feedback-redirects.mjs';

const leadCaptureSource = fileURLToPath(new URL('../packages/lead-capture/src', import.meta.url));
const ownModules = fileURLToPath(new URL('./node_modules', import.meta.url));

/** @type {import('next').NextConfig} */
const nextConfig = {
  // Standalone server output → minimal prod image (.next/standalone + server.js).
  // The deploy Dockerfile copies only standalone + static + public.
  output: 'standalone',
  // For local development, basePath is '/'
  // This file will be overwritten during deployment with the appropriate basePath
  // The lead capture screens are the source of the @foundryx/lead-capture
  // package: one copy, compiled here with this app's own node_modules.
  experimental: { externalDir: true },
  webpack(config) {
    config.module.rules.push({ include: leadCaptureSource, resolve: { modules: [ownModules] } });
    return config;
  },
  images: {},
  // Dev-only: allow the Cloudflare quick tunnel (Meta Embedded Signup needs a
  // public HTTPS origin - see plan 04 runbook) to hit the dev server's assets.
  allowedDevOrigins: ['*.trycloudflare.com'],
  // Old idea URLs -> feedback paths, permanent (lane FEEDBACK-RENAME).
  async redirects() {
    return FEEDBACK_REDIRECTS;
  },
};

export default nextConfig;
