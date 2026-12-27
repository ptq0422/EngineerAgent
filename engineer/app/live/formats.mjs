export const textFormat = /\.(txt|md|csv|tsv|json|ya?ml|ini|toml|xml)$/i;
export const officeFormat = /\.(pdf|docx|xlsx)$/i;
export const imageFormat = /\.(png|jpe?g|webp)$/i;
export const isReference = name => textFormat.test(name) || officeFormat.test(name) || imageFormat.test(name);
export const acceptedFiles = ".pdf,.docx,.xlsx,.txt,.md,.csv,.tsv,.json,.yaml,.yml,.ini,.toml,.xml,image/png,image/jpeg,image/webp";
