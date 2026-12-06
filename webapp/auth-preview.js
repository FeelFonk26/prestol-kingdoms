const status = document.getElementById('status');
const login = document.getElementById('login');
const create = document.getElementById('create');
const logout = document.getElementById('logout');
const link = document.getElementById('link');
let signedIn = false;
function controls(busy) {
  login.disabled = busy || signedIn;
  create.disabled = logout.disabled = busy || !signedIn;
  link.disabled = busy || signedIn;
}
async function run(action) {
  controls(true);
  try { await action(); }
  catch (error) { status.textContent = error.message || 'Ошибка'; }
  finally { controls(false); }
}
login.onclick = () => run(async () => {
  await PrestolAuth.login(link.value.trim() || undefined);
  signedIn = true;
  link.value = '';
  const account = await PrestolAuth.me();
  status.textContent = 'Вход выполнен: ' + account.platform + ' / ' + account.account_id;
});
create.onclick = () => run(async () => {
  const result = await PrestolAuth.createLink();
  status.textContent = 'Код для ' + result.target_platform + ': ' + result.link_token;
});
logout.onclick = () => run(async () => {
  try { await PrestolAuth.logout(); }
  finally { signedIn = false; status.textContent = 'Сессия завершена'; }
});
