import { catalogueChunks } from "../../web-ui/build.mts";
import { defineConfig } from "vite";

export default defineConfig({
  build: { rolldownOptions: catalogueChunks },
  resolve: { dedupe: ["react", "react-dom"] },
  server: { fs: { allow: [".", "../../web-ui"] } },
});
