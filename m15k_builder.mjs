import fs from "node:fs/promises";
import { FileBlob, SpreadsheetFile } from "@oai/artifact-tool";

const inputPath = process.argv[2];
const mode = process.argv[3] ?? "inspect";
const outputPath = process.argv[4];

if (!inputPath) {
  throw new Error("Missing input workbook path");
}

const input = await FileBlob.load(inputPath);
const workbook = await SpreadsheetFile.importXlsx(input);

if (mode === "inspect") {
  const summary = await workbook.inspect({
    kind: "workbook,sheet,table",
    maxChars: 12000,
    tableMaxRows: 20,
    tableMaxCols: 20,
    tableMaxCellChars: 120,
  });
  console.log(summary.ndjson);

  for (let i = 0; i < workbook.worksheets.items.length; i += 1) {
    const sheet = workbook.worksheets.getItemAt(i);
    const region = await workbook.inspect({
      kind: "region",
      sheetId: sheet.name,
      range: "A1:Z200",
      maxChars: 20000,
      tableMaxRows: 200,
      tableMaxCols: 26,
      tableMaxCellChars: 160,
    });
    console.log(`---SHEET ${sheet.name}---`);
    console.log(region.ndjson);
  }
  process.exit(0);
}

if (mode === "inspectTarget") {
  const sheet = workbook.worksheets.getItem("零件参数");
  const target = sheet.getRange("D19:H22");
  console.log(JSON.stringify({
    values: target.values,
    formulas: target.formulas,
    displayFormulas: target.displayFormulas,
    e22NumberFormat: sheet.getRange("E22").format.numberFormat,
    d22NumberFormat: sheet.getRange("D22").format.numberFormat,
    f22NumberFormat: sheet.getRange("F22").format.numberFormat,
  }, null, 2));
  const style = await workbook.inspect({
    kind: "computedStyle",
    sheetId: sheet.name,
    range: "D19:H22",
    maxChars: 8000,
  });
  console.log(style.ndjson);
  process.exit(0);
}

if (mode === "edit") {
  if (!outputPath) {
    throw new Error("Missing output workbook path");
  }
  const sheet = workbook.worksheets.getItem("零件参数");
  const before = sheet.getRange("D19:H22").values;
  sheet.getRange("E22").values = [[8]];
  workbook.recalculate();

  const after = sheet.getRange("D19:H22").values;
  console.log(JSON.stringify({ before, after }, null, 2));

  const errors = await workbook.inspect({
    kind: "match",
    searchTerm: "#REF!|#DIV/0!|#VALUE!|#NAME\\?|#N/A|#NUM!|#NULL!|#SPILL!|#CALC!",
    options: { useRegex: true, maxResults: 300 },
    summary: "final formula error scan",
  });
  console.log(errors.ndjson);

  const preview = await workbook.render({
    sheetName: sheet.name,
    range: "A19:H22",
    scale: 2,
    format: "png",
  });
  if (process.env.PREVIEW_PATH) {
    await fs.writeFile(process.env.PREVIEW_PATH, new Uint8Array(await preview.arrayBuffer()));
  }

  const output = await SpreadsheetFile.exportXlsx(workbook);
  await output.save(outputPath);

  const reopened = await SpreadsheetFile.importXlsx(await FileBlob.load(outputPath));
  const reopenedSheet = reopened.worksheets.getItem("零件参数");
  const verify = await reopened.inspect({
    kind: "region",
    sheetId: reopenedSheet.name,
    range: "D19:H22",
    maxChars: 5000,
    tableMaxRows: 10,
    tableMaxCols: 8,
    tableMaxCellChars: 120,
  });
  console.log("---REOPENED---");
  console.log(verify.ndjson);
  process.exit(0);
}

throw new Error(`Unknown mode: ${mode}`);
