import { createHash } from "node:crypto";

const componentStringFields = ["name", "spec", "category", "unit", "standard", "material", "part_number", "description"];
const units = new Set(["mm", "cm", "m", "in", "ft"]);

function isCoordinate(value: unknown): value is number[] {
  return Array.isArray(value) && (value.length === 2 || value.length === 3) &&
    value.every(item => typeof item === "number" && Number.isFinite(item));
}

export function validateComponentMetadata(value: unknown) {
  const errors: string[] = [];
  if (!value || typeof value !== "object" || Array.isArray(value)) {
    return ["元数据根节点必须是块名到配置的对象。"];
  }
  const rows = Object.entries(value);
  if (!rows.length) errors.push("元数据至少需要包含一个块配置。");
  for (const [blockName, row] of rows) {
    if (!blockName.trim() || !row || typeof row !== "object" || Array.isArray(row)) {
      errors.push(`块 ${blockName || "(空名称)"} 的配置必须是对象。`);
      continue;
    }
    const item = row as Record<string, unknown>;
    for (const field of componentStringFields) {
      if (field in item && typeof item[field] !== "string") errors.push(`块 ${blockName} 的 ${field} 必须是字符串。`);
    }
    if ("aliases" in item && (!Array.isArray(item.aliases) || !item.aliases.every(alias => typeof alias === "string"))) {
      errors.push(`块 ${blockName} 的 aliases 必须是字符串数组。`);
    }
    for (const field of ["size", "base_point"]) {
      if (field in item && !isCoordinate(item[field])) errors.push(`块 ${blockName} 的 ${field} 必须是 2 或 3 个有限数字。`);
    }
    if ("ports" in item) {
      if (!item.ports || typeof item.ports !== "object" || Array.isArray(item.ports)) {
        errors.push(`块 ${blockName} 的 ports 必须是名称到坐标的对象。`);
      } else {
        for (const [name, point] of Object.entries(item.ports)) {
          if (!name.trim() || !isCoordinate(point)) errors.push(`块 ${blockName} 的接口 ${name || "(空名称)"} 坐标无效。`);
        }
      }
    }
  }
  return errors;
}

export function validateCadTemplateProfile(value: unknown) {
  if (!value || typeof value !== "object" || Array.isArray(value)) return ["模板档案必须是 JSON 对象。"];
  const profile = value as Record<string, unknown>;
  const errors: string[] = [];
  if ("title" in profile && typeof profile.title !== "string") errors.push("title 必须是字符串。");
  if ("page_size" in profile && typeof profile.page_size !== "string") errors.push("page_size 必须是字符串。");
  if ("unit" in profile && (typeof profile.unit !== "string" || !units.has(profile.unit))) {
    errors.push("unit 必须是 mm、cm、m、in 或 ft。");
  }
  for (const field of ["layers", "layouts"]) {
    if (field in profile && (!Array.isArray(profile[field]) || !profile[field].every(item => typeof item === "string"))) {
      errors.push(`${field} 必须是字符串数组。`);
    }
  }
  if ("title_block" in profile && (!profile.title_block || typeof profile.title_block !== "object" || Array.isArray(profile.title_block))) {
    errors.push("title_block 必须是对象。");
  } else if (profile.title_block) {
    const title = profile.title_block as Record<string, unknown>;
    if ("handle" in title && (typeof title.handle !== "string" || !/^[a-f0-9]+$/i.test(title.handle))) {
      errors.push("title_block.handle 必须是块参照的十六进制句柄。");
    }
    if ("fields" in title && (!title.fields || typeof title.fields !== "object" || Array.isArray(title.fields) ||
        !Object.entries(title.fields).every(([label, tag]) => label.trim() && typeof tag === "string" && tag.trim()))) {
      errors.push("title_block.fields 必须是字段名到属性标签的映射。");
    }
    if ("text_slots" in title && (!title.text_slots || typeof title.text_slots !== "object" || Array.isArray(title.text_slots) ||
        !Object.entries(title.text_slots).every(([label, slot]) => label.trim() && Array.isArray(slot) && slot.length === 5 &&
          slot.every(value => typeof value === "number" && Number.isFinite(value)) && slot[0] < slot[2] &&
          slot[4] > 0 && slot[4] <= slot[3] - slot[1]))) {
      errors.push("title_block.text_slots 需要有效的插入坐标、格线边界和字高。");
    }
  }
  const area = profile.model_area;
  if ("model_area" in profile && (!Array.isArray(area) || area.length !== 4 ||
      !area.every(value => typeof value === "number" && Number.isFinite(value)) || area[0] >= area[2] || area[1] >= area[3])) {
    errors.push("model_area 必须是 [最小 X, 最小 Y, 最大 X, 最大 Y]。");
  }
  if ("plot" in profile && (!profile.plot || typeof profile.plot !== "object" || Array.isArray(profile.plot))) {
    errors.push("plot 必须是对象。");
  }
  return errors;
}

export function templateTechnicalMetadata(name: string, bytes: Buffer, profile: unknown) {
  const dwgVersion = bytes.toString("ascii", 0, 6);
  const digest = createHash("sha256").update(bytes).digest("hex");
  const profileObject = profile && typeof profile === "object" && !Array.isArray(profile)
    ? profile as Record<string, unknown> : null;
  const missing = [
    !profileObject || typeof profileObject.page_size !== "string" || !profileObject.page_size.trim() ? "page_size" : null,
    !profileObject || typeof profileObject.unit !== "string" || !units.has(profileObject.unit) ? "unit" : null,
    !profileObject || !Array.isArray(profileObject.layers) || !profileObject.layers.length ? "layers" : null,
    !profileObject || !Array.isArray(profileObject.layouts) || !profileObject.layouts.length ? "layouts" : null,
    !profileObject?.title_block || typeof profileObject.title_block !== "object" || Array.isArray(profileObject.title_block) || !Object.keys(profileObject.title_block).length
      ? "title_block" : null,
    !profileObject?.plot || typeof profileObject.plot !== "object" || Array.isArray(profileObject.plot) || !Object.keys(profileObject.plot).length ? "plot" : null,
  ].filter((field): field is string => field !== null);
  return {
    name,
    size: bytes.length,
    dwgVersion,
    sha256: digest,
    profile: profileObject,
    missingProfileFields: missing,
    profileComplete: missing.length === 0,
  };
}
