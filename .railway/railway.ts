import { defineRailway, github, project, service, volume } from "railway/iac";
// This repository manages only its own resources in the environment. Other
// repositories export their own partial name.
// See https://docs.railway.com/infrastructure-as-code#multi-repo-projects
export const partial = "auto-ki-backend";
export default defineRailway(() => {
  // Bestehendes Volume (Mount /data, DB und Backups). Muss hier stehen, sonst plant IaC das Abhaengen.
  const data = volume("auto-ki-backend-volume", { sizeMB: 500, region: "europe-west4-drams3a" });
  const autoKiBackend = service("auto-ki-backend", {
    source: github("EsadUenal/auto-ki-backend", { branch: "master", checkSuites: false }),
    build: { buildEnvironment: "V3", builder: "DOCKERFILE", dockerfilePath: "Dockerfile" },
    healthcheck: "/health",
    healthcheckTimeout: 300,
    replicas: { "europe-west4-drams3a": 1 },
    deploy: { drainingSeconds: 90, restartPolicyType: "ON_FAILURE", restartPolicyMaxRetries: 10 },
    domains: ["api.getenfal.de"],
    volumeMounts: { "/data": data },
  });

  return project("successful-prosperity", {
    variables: { managed: false },
    resources: [autoKiBackend, data],
  });
});
