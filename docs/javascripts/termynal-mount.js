(() => {
  const mounted = new WeakSet();

  class ClioTermynal {
    constructor(container, options = {}) {
      this.container = container;
      this.pfx = `data-${options.prefix || "ty"}`;
      this.originalStartDelay = this.startDelay =
        options.startDelay ?? (parseFloat(container.getAttribute(`${this.pfx}-startDelay`)) || 400);
      this.originalTypeDelay = this.typeDelay =
        options.typeDelay ?? (parseFloat(container.getAttribute(`${this.pfx}-typeDelay`)) || 35);
      this.originalLineDelay = this.lineDelay =
        options.lineDelay ?? (parseFloat(container.getAttribute(`${this.pfx}-lineDelay`)) || 450);
      this.progressLength =
        options.progressLength ?? (parseFloat(container.getAttribute(`${this.pfx}-progressLength`)) || 32);
      this.progressChar =
        options.progressChar ?? (container.getAttribute(`${this.pfx}-progressChar`) || "━");
      this.progressPercent =
        options.progressPercent ?? (parseFloat(container.getAttribute(`${this.pfx}-progressPercent`)) || 100);
      this.cursor =
        options.cursor ?? (container.getAttribute(`${this.pfx}-cursor`) || "▋");
      this._runId = 0;
      this.loadLines();
      this.init();
    }

    loadLines() {
      const finish = this.generateFinish();
      finish.style.visibility = "hidden";
      this.container.appendChild(finish);
      this.lines = [...this.container.querySelectorAll(`[${this.pfx}]`)];
      for (const line of this.lines) {
        line.style.visibility = "hidden";
        this.container.appendChild(line);
      }
      const restart = this.generateRestart();
      restart.style.visibility = "hidden";
      this.container.appendChild(restart);
      this.container.setAttribute("data-termynal", "");
    }

    init() {
      const style = getComputedStyle(this.container);
      if (style.height && style.height !== "0px" && !this.container.style.minHeight) {
        this.container.style.minHeight = style.height;
      }
      this.container.setAttribute("data-termynal", "");
      this.container.innerHTML = "";
      for (const line of this.lines) {
        line.style.visibility = "visible";
      }
      this.start();
    }

    async start() {
      const runId = ++this._runId;
      this.addFinish();
      await this._wait(this.startDelay);

      for (const line of this.lines) {
        if (runId !== this._runId) return;
        const type = line.getAttribute(this.pfx);
        const delay = parseFloat(line.getAttribute(`${this.pfx}-delay`)) || this.lineDelay;

        if (type === "input") {
          line.setAttribute(`${this.pfx}-cursor`, this.cursor);
          await this.type(line, runId);
          if (runId !== this._runId) return;
          await this._wait(delay);
        } else if (type === "progress") {
          await this.progress(line, runId);
          if (runId !== this._runId) return;
          await this._wait(delay);
        } else {
          this.container.appendChild(line);
          await this._wait(delay);
        }

        line.removeAttribute(`${this.pfx}-cursor`);
      }

      if (runId !== this._runId) return;
      this.addRestart();
      this.finishElement.style.visibility = "hidden";
      this.lineDelay = this.originalLineDelay;
      this.typeDelay = this.originalTypeDelay;
      this.startDelay = this.originalStartDelay;
    }

    generateRestart() {
      const restart = document.createElement("button");
      restart.type = "button";
      restart.onclick = (e) => {
        e.preventDefault();
        this.lineDelay = this.originalLineDelay;
        this.typeDelay = this.originalTypeDelay;
        this.startDelay = this.originalStartDelay;
        this.container.innerHTML = "";
        this.init();
      };
      restart.setAttribute("data-terminal-control", "");
      restart.textContent = "restart ↻";
      return restart;
    }

    generateFinish() {
      const finish = document.createElement("button");
      finish.type = "button";
      finish.onclick = (e) => {
        e.preventDefault();
        this.lineDelay = 0;
        this.typeDelay = 0;
        this.startDelay = 0;
      };
      finish.setAttribute("data-terminal-control", "");
      finish.textContent = "fast →";
      this.finishElement = finish;
      return finish;
    }

    addRestart() {
      this.container.appendChild(this.generateRestart());
    }

    addFinish() {
      this.container.appendChild(this.generateFinish());
    }

    async type(line, runId) {
      const chars = [...line.textContent];
      line.textContent = "";
      this.container.appendChild(line);

      for (const ch of chars) {
        if (runId !== this._runId) return;
        const delay = parseFloat(line.getAttribute(`${this.pfx}-typeDelay`)) || this.typeDelay;
        await this._wait(delay);
        line.textContent += ch;
      }
    }

    async progress(line, runId) {
      const progressLength =
        parseFloat(line.getAttribute(`${this.pfx}-progressLength`)) || this.progressLength;
      const progressChar = line.getAttribute(`${this.pfx}-progressChar`) || this.progressChar;
      const progressPercent =
        parseFloat(line.getAttribute(`${this.pfx}-progressPercent`)) || this.progressPercent;
      const chars = progressChar.repeat(progressLength);
      line.textContent = "";
      this.container.appendChild(line);

      for (let i = 1; i <= chars.length; i += 1) {
        if (runId !== this._runId) return;
        await this._wait(this.typeDelay);
        const percent = Math.round((i / chars.length) * 100);
        line.textContent = `${chars.slice(0, i)} ${percent}%`;
        if (percent > progressPercent) break;
      }
    }

    _wait(ms) {
      return new Promise((resolve) => setTimeout(resolve, ms));
    }
  }

  function mountTermynals() {
    for (const node of document.querySelectorAll(".termy[data-termynal]")) {
      if (mounted.has(node)) continue;
      mounted.add(node);
      new ClioTermynal(node);
    }
  }

  mountTermynals();
  if (typeof document$ !== "undefined") {
    document$.subscribe(mountTermynals);
  }
})();
