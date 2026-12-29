import type {CallbackFun} from '/@/coreService';
import {PyShell} from '/@/pyshell';
import {installerArgs, installerPath} from '/@/config';
import logger from '/@/logger';
export const createInstaller: CallbackFun = async (ctx, next) => {
  let installer: PyShell | null = null;
  try {
    installer = new PyShell(installerPath, installerArgs, process.platform === 'win32');
  } catch (err) {
    ctx.onError(err);
    ctx.backendStopped('无法启动安装检查，请重新解压完整包。');
    return null;
  }

  let failed = false;
  function fail() {
    if (failed) return;
    failed = true;
    ctx.backendStopped('安装或更新失败，未启动服务。请将完整包解压到新目录，保留原配置备份。');
  }
  installer.on('error', (err: Error) => {
    logger.error('installer.error:' + err);
    fail();
  });
  installer.finished((err: Error | null, code: number | null, signal: string | null) => {
    if (failed || err || code !== 0 || signal) return fail();
    void next();
  });
  installer.on('message', function (message) {
    ctx.sendLaunchLog(message);
  });
  installer.on('stderr', function (message: string) {
    ctx.sendLaunchLog(message);
  });

  installer.on('pythonError', err => {
    ctx.onError('alas pythonError :' + err);
    fail();
  });

  return installer;
};
