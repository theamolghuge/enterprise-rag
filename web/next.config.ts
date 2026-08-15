import type { NextConfig } from "next";

const config: NextConfig = {
  reactStrictMode: true,
  // Next writes its own AGENTS.md and CLAUDE.md on dev startup. This repo maintains a
  // curated AGENTS.md at the root as the knowledge base, and a generated one here would
  // compete with it.
  agentRules: false,
};

export default config;
