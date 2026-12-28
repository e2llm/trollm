// Keep the local catalogues in cacheable static JS chunks. Eager imports
// make every language available before the user opens the menu.
export const catalogueChunks = {
  output: {
    codeSplitting: {
      groups: [
        {
          name: "languages",
          test: /[/\\]src[/\\]locales[/\\][\w-]+\.json$/,
          maxSize: 320 * 1024,
        },
      ],
    },
  },
};
