import { describe, expect, it } from "vitest";
import { docxBytes } from "../api/docx";

describe("buildDocx", () => {
  it("packs the text into a Word file", () => {
    const bytes = docxBytes("བཀྲ་ཤིས།\nsecond line");
    expect(bytes[0]).toBe(0x50);
    expect(bytes[1]).toBe(0x4b);
    const xml = new TextDecoder().decode(bytes);
    expect(xml).toContain("བཀྲ་ཤིས།");
    expect(xml).toContain("second line");
    expect(xml).toContain("word/document.xml");
  });
});
