import { describe, expect, it } from "vitest";

import { classifyHost, findFileSharingLinks } from "./links.js";

describe("file-sharing links", () => {
  it("finds sharing hosts by kind and keeps only the host", () => {
    const text = [
      "Here: https://drive.google.com/file/d/abc123/view?usp=sharing",
      "and https://www.dropbox.com/s/xyz/passport.pdf?dl=0",
      "also we.tl/t-123 and https://1drv.ms/b/s!secret",
      "my site https://example.test/about",
    ].join("\n");
    expect(findFileSharingLinks(text)).toEqual([
      { host: "drive.google.com", kind: "google_drive" },
      { host: "www.dropbox.com", kind: "dropbox" },
      { host: "1drv.ms", kind: "onedrive" },
      { host: "we.tl", kind: "wetransfer" },
    ]);
  });

  it("reads links from HTML hrefs", () => {
    expect(findFileSharingLinks("", '<a href="https://app.box.com/s/1">files</a>')).toEqual([
      { host: "app.box.com", kind: "other_file_sharing" },
    ]);
  });

  it("ignores lookalike hosts", () => {
    expect(classifyHost("drive.google.com.evil.test")).toBeNull();
    expect(classifyHost("notdropbox.com")).toBeNull();
  });
});
