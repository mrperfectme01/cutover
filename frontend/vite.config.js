import react from '@vitejs/plugin-react'

export default {
  plugins: [react()],
  server: { port: 5180, strictPort: true, proxy: { '/api': 'http://127.0.0.1:8020' } },
}
