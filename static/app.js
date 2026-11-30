(function () {
  const themeToggle = document.getElementById('themeToggle');
  function updateThemeButton() {
    if (!themeToggle) return;
    const dark = document.documentElement.dataset.theme !== 'light';
    const label = dark ? 'Switch to light mode' : 'Switch to dark mode';
    themeToggle.textContent = dark ? '☀' : '☾';
    themeToggle.setAttribute('aria-label', label);
    themeToggle.setAttribute('title', label);
    themeToggle.setAttribute('aria-pressed', String(dark));
  }
  if (themeToggle) {
    updateThemeButton();
    themeToggle.addEventListener('click', () => {
      const next = document.documentElement.dataset.theme === 'dark' ? 'light' : 'dark';
      document.documentElement.dataset.theme = next;
      localStorage.setItem('school-companion-theme', next);
      updateThemeButton();
    });
  }

  const rules = document.getElementById('rules');
  function updateRules() {
    if (!rules) return;
    const rows = Array.from(rules.querySelectorAll('.rule-row'));
    rows.forEach((row, index) => {
      row.querySelector('.drag-index').textContent = index + 1;
      row.querySelector('.move-up').disabled = index === 0;
      row.querySelector('.move-down').disabled = index === rows.length - 1;
    });
  }
  if (rules) {
    rules.addEventListener('click', event => {
      const row = event.target.closest('.rule-row');
      if (!row) return;
      if (event.target.closest('.remove-rule')) row.remove();
      if (event.target.closest('.move-up') && row.previousElementSibling) rules.insertBefore(row, row.previousElementSibling);
      if (event.target.closest('.move-down') && row.nextElementSibling) rules.insertBefore(row.nextElementSibling, row);
      updateRules();
    });
    document.getElementById('addRule').addEventListener('click', () => {
      rules.appendChild(document.getElementById('ruleTemplate').content.cloneNode(true));
      updateRules();
    });
    updateRules();
  }

  const calendarRules = document.getElementById('calendarRules');
  if (calendarRules) {
    calendarRules.addEventListener('click', event => {
      if (event.target.closest('.remove-calendar-rule')) {
        event.target.closest('.calendar-rule-row').remove();
      }
    });
    document.getElementById('addCalendarRule').addEventListener('click', () => {
      calendarRules.appendChild(document.getElementById('calendarRuleTemplate').content.cloneNode(true));
    });
  }

  if (window.SCHOOL_COMPANION_LOAD_GRADES) {
    fetch('/api/grades').then(response => response.json()).then(data => {
      if (!data.grades) return;
      document.querySelectorAll('[data-grade-key]').forEach(cell => {
        const values = data.grades[cell.dataset.gradeKey] || [];
        const selected = values.find(item => String(item.term).toUpperCase() === window.SCHOOL_COMPANION_GRADE_TERM);
        cell.textContent = selected ? selected.grade : '—';
      });
    }).catch(() => {});
  }
})();
