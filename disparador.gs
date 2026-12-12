/**
 * Disparador del aviso de correo UPM.
 *
 * El cron de GitHub Actions es muy poco fiable (en este repo se ejecutaba ~2
 * veces al dia). Este script de Apps Script lanza el workflow cada 5 minutos
 * con la API de GitHub; cada ejecucion comprueba el buzon cada minuto durante
 * 4,5 minutos, asi que el aviso llega con ~1 minuto de retraso.
 *
 * Configuracion (Propiedades de la secuencia de comandos, no en el codigo):
 *   GITHUB_TOKEN = token "fine-grained" solo para el repo b3rn161/webmail-UPM,
 *                  permiso "Actions: Read and write" (nada mas).
 *
 * Uso: ejecuta una vez `instalar` (pide permisos). `desinstalar` lo apaga.
 */
const REPO = 'b3rn161/webmail-UPM';
const WORKFLOW = 'avisos.yml';

function lanzarWorkflow() {
  const token = PropertiesService.getScriptProperties().getProperty('GITHUB_TOKEN');
  if (!token) throw new Error('Falta la propiedad GITHUB_TOKEN');
  const r = UrlFetchApp.fetch(
    `https://api.github.com/repos/${REPO}/actions/workflows/${WORKFLOW}/dispatches`,
    {
      method: 'post',
      contentType: 'application/json',
      headers: {
        Authorization: 'Bearer ' + token,
        Accept: 'application/vnd.github+json',
        'X-GitHub-Api-Version': '2022-11-28',
      },
      payload: JSON.stringify({ ref: 'main' }),
      muteHttpExceptions: true,
    }
  );
  if (r.getResponseCode() !== 204) {
    throw new Error('GitHub devolvio ' + r.getResponseCode() + ': ' + r.getContentText().slice(0, 200));
  }
}

function instalar() {
  desinstalar();
  ScriptApp.newTrigger('lanzarWorkflow').timeBased().everyMinutes(5).create();
}

function desinstalar() {
  ScriptApp.getProjectTriggers()
    .filter((t) => t.getHandlerFunction() === 'lanzarWorkflow')
    .forEach((t) => ScriptApp.deleteTrigger(t));
}
