import { listWorkspace, readWorkspaceFile } from "./workspace-catalog";
import { isTextFile } from "./workspace-files";

const common = new Set(["the", "and", "for", "with", "this", "that", "请帮", "帮我", "工作", "作区", "文件", "检索", "查询", "查找", "里面", "内容", "是什么", "什么", "告诉", "结果"]);

function keywords(query) {
  const pieces = query.toLowerCase().match(/[a-z0-9][a-z0-9._-]{1,63}|\p{Script=Han}+/gu) ?? [];
  return [...new Set(pieces.flatMap(piece => /\p{Script=Han}/u.test(piece) && piece.length > 3
    ? [piece, ...Array.from({ length: piece.length - 1 }, (_, index) => piece.slice(index, index + 2))]
    : [piece]))].filter(piece => piece.length >= 2 && !common.has(piece)).slice(0, 60);
}

export async function searchWorkspace(root, query, excluded = []) {
  const terms = keywords(query.slice(0, 2000));
  if (!terms.length) return { hits: [], filenames: [] };
  const { files } = await listWorkspace(root);
  const score = value => terms.reduce((total, term) => total + (value.includes(term) ? term.length : 0), 0);
  const ranked = files.filter(({ path }) => !excluded.includes(path))
    .map(({ path }) => ({ path, nameScore: score(path.toLowerCase()) }))
    .sort((a, b) => b.nameScore - a.nameScore);
  const filenames = ranked.filter(item => item.nameScore && !isTextFile(item.path)).slice(0, 8).map(item => item.path);
  const candidates = ranked.filter(item => isTextFile(item.path) &&
    (item.nameScore || !/(?:^|\/)回复-[a-f0-9-]{36}\.md$/iu.test(item.path))).slice(0, 180);
  const termsByLength = [...terms].sort((a, b) => b.length - a.length);
  const matches = [];
  for (let start = 0; start < candidates.length; start += 12) {
    const hits = await Promise.all(candidates.slice(start, start + 12).map(async ({ path, nameScore }) => {
      try {
        const bytes = await readWorkspaceFile(root, path, 200_000);
        if (!bytes) return null;
        const content = new TextDecoder("utf-8", { fatal: true }).decode(bytes);
        const lower = content.toLowerCase();
        const strength = 3 * nameScore + score(lower);
        if (!strength) return null;
        const firstTerm = termsByLength.find(term => lower.includes(term));
        const offset = firstTerm ? Math.max(0, lower.indexOf(firstTerm) - 420) : 0;
        return { path, content: content.slice(offset, offset + 1800), strength };
      } catch { return null; }
    }));
    matches.push(...hits.filter(Boolean));
  }
  const hits = matches.sort((a, b) => b.strength - a.strength).slice(0, 6).map(({ path, content }) => ({ path, content }));
  return { hits, filenames };
}
