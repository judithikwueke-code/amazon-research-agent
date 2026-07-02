module.exports = {
  apps: [
    {
      name: 'amazon-research-agent',
      script: '.venv/bin/python3',
      args: 'ui/app.py',
      cwd: '/var/www/amazon-research-agent',
      instances: 1,
      autorestart: true,
      watch: false,
      max_memory_restart: '300M',
      env: {
        DASHBOARD_HOST: '127.0.0.1',
        DASHBOARD_PORT: '5050',
      },
    },
  ],
};
