"use client";

// The last resort: an error in the root layout itself. It replaces the whole document, so it
// carries its own <html> and <body> and plain styles.
export default function GlobalError({ reset }: { error: Error; reset: () => void }) {
  return (
    <html lang="en">
      <body
        style={{
          fontFamily: "system-ui, sans-serif",
          display: "grid",
          placeItems: "center",
          minHeight: "100vh",
          margin: 0,
        }}
      >
        <div style={{ textAlign: "center", maxWidth: 420 }}>
          <h1 style={{ fontSize: 18 }}>Lanyard hit a problem</h1>
          <p style={{ color: "#5b6478", fontSize: 14 }}>Nothing was lost. Reload to try again.</p>
          <button
            type="button"
            onClick={reset}
            style={{
              padding: "8px 14px",
              borderRadius: 8,
              border: 0,
              background: "#4f46e5",
              color: "#fff",
              cursor: "pointer",
            }}
          >
            Try again
          </button>
        </div>
      </body>
    </html>
  );
}
