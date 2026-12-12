import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { App } from "../app/App";
import { Api, apiInfo } from "../httpBridge";
import "../style.css";
import "../app/app.css";

document.body.classList.add("app-body");
const root = createRoot(document.getElementById("root")!);

function Boot({ text, error, retry }: { text: string; error?: boolean; retry?: () => void }) {
  return (
    <div className="boot">
      <div>
        {!error && <div className="spinner" aria-hidden />}
        <p className={error ? "error" : undefined} role={error ? "alert" : "status"}>{text}</p>
        {retry && <p style={{ marginTop: 12 }}><button className="btn" onClick={retry}>Tekrar dene</button></p>}
      </div>
    </div>
  );
}

async function start() {
  root.render(<Boot text="Çekirdek açılıyor…" />);
  try {
    const api = new Api(await apiInfo());
    // Çekirdek portu basıp dinlemeye başlayana kadar (keychain izni sorulabilir) bekle.
    await api.ready();
    root.render(<StrictMode><App api={api} /></StrictMode>);
  } catch (err) {
    root.render(<Boot error text={`Çekirdek başlatılamadı: ${err instanceof Error ? err.message : String(err)}`} retry={() => void start()} />);
  }
}
void start();
