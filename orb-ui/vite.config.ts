import react from '@vitejs/plugin-react';
import { defineConfig } from 'vite';
// Built into ../phantom_voice/orb_page so the app needs no Node to run.
export default defineConfig({ base: './', plugins: [react()], build: { outDir: '../phantom_voice/orb_page', emptyOutDir: true } });
