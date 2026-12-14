module.exports = function guardStylesheetRemoval(source) {
  // A stylesheet can already be detached when a later HMR load or error event fires.
  return source.replace(/\b([\w$]+)\.parentNode\.removeChild\(\1\)/g, "$1.remove()");
};
