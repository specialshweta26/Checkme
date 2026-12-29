"use client";

import { useEffect, useState } from "react";
import Link from "next/link";
import { SiteFooter, SiteNav } from "./components/SiteChrome";
import { detectPlatform, latestInstallers, type Installers, type Platform } from "./downloads";
import { mascotFilter } from "./components/mascots";
import { getMe } from "./lib";

export default function Home() {
  const [signedIn, setSignedIn] = useState(false);
  const [os, setOs] = useState<Platform>("other");
  const [installers, setInstallers] = useState<Installers>({ page: "/download" });

  useEffect(() => {
    setOs(detectPlatform());
    void latestInstallers().then(setInstallers);
    getMe().then((me) => setSignedIn(Boolean(me)));
  }, []);

  const downloadHref = os === "windows" ? installers.windows || "/download" : "/download#mac-install";
  const downloadLabel = os === "windows" ? "Download for Windows" : os === "mac" ? "Install for Mac" : "Download the app";

  return (
    <div className="site">
      <div className="site-top">
        <SiteNav signedIn={signedIn} />
        <section className="site-hero">
          <div className="site-hero-copy">
            <h1>Hand it to Lumio.</h1>
            <p className="site-lead">
              Your private assistant for mail, calendar, files and the computer in front of you. It does the work, and asks
              before anything goes out.
            </p>
            <div className="site-cta">
              <Link className="site-btn primary" href={signedIn ? "/chat" : "/login"}>
                {signedIn ? "Open Lumio" : "Get started"}
              </Link>
              <a className="site-btn" href={downloadHref}>
                {downloadLabel}
              </a>
            </div>
            <p className="site-hero-note">Works in your browser, on Mac and on Windows.</p>
          </div>
          <div className="site-show">
            <img className="site-pal" src="/agents/04-cheer.png" alt="" />
            <div className="site-demo" role="img" aria-label="Example: Lumio finds a flight and waits for your approval before booking it">
              <p className="you">Book Mumbai to Goa, 22 Nov, one way.</p>
              <div className="bot">
                <img src="/agents/01-wave.png" alt="" />
                <p>I found a morning flight that lands before your 2 pm check-in. Shall I book it?</p>
              </div>
              <div className="site-ask">
                <div>
                  <strong>BOM to GOI, 9:10</strong>
                  <small>Waiting for your yes</small>
                </div>
                <span>Change</span>
                <span className="yes">Approve</span>
              </div>
            </div>
          </div>
        </section>
      </div>
      <main>
        <section className="site-product" id="product">
          <h2>A small team that gets on with it</h2>
          <div className="site-feature-grid">
            <article>
              <h3>It uses a real computer</h3>
              <p>Watch the live screen, take over, or leave the booking to Lumio. On the web it is a secure cloud desktop. In the app it is your own files, apps and Chrome.</p>
              <img src="/agents/06-presenter.png" alt="" style={{ filter: mascotFilter("#10b981") }} />
            </article>
            <article>
              <h3>Mail and calendar, sorted</h3>
              <p>It reads, drafts and schedules. You say yes before anything is sent.</p>
              <img src="/agents/02-support.png" alt="" />
            </article>
            <article>
              <h3>Teach it once</h3>
              <p>Show Lumio a task on your screen. It keeps the skill and runs it again.</p>
              <img src="/agents/03-thinker.png" alt="" style={{ filter: mascotFilter("#8b5cf6") }} />
            </article>
            <article>
              <h3>Yours alone</h3>
              <p>Sign in with the account you already use. Your connections, files and saved sign-ins stay in your own workspace.</p>
              <img src="/agents/09-proud.png" alt="" />
            </article>
          </div>
        </section>

        <section className="site-paths" id="start">
          <h2>Start where you are</h2>
          <div className="site-path-grid">
            <Link className="site-path" href="/login">
              <strong>Sign in</strong>
              <span>Google, Microsoft or email. One private workspace for mail, calendar and your apps.</span>
              <em>Continue</em>
            </Link>
            <Link className="site-path" href="/chat">
              <strong>Use the web app</strong>
              <span>Nothing to install. Lumio works on a cloud computer you can watch.</span>
              <em>Open in browser</em>
            </Link>
            <Link className="site-path featured" href="/download">
              <strong>Get the desktop app</strong>
              <span>For Mac and Windows. Lumio works with the files, apps and Chrome on your computer.</span>
              <em>Download</em>
            </Link>
          </div>
        </section>
      </main>
      <SiteFooter />
    </div>
  );
}
