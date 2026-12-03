const path = require('path');
const BundleTracker = require('webpack-bundle-tracker');
const MiniCssExtractPlugin = require('mini-css-extract-plugin');
const Dotenv = require('dotenv-webpack');

module.exports = {
  target: 'web',
  context: path.join(__dirname, '../'),
  entry: {
    dashboard: path.resolve(__dirname, '../connect_labs/static/js/dashboard'),
    vendors: path.resolve(__dirname, '../connect_labs/static/js/vendors'),
    tailwind: path.resolve(__dirname, '../tailwind/tailwind.css'),
    mapbox: path.resolve(__dirname, '../connect_labs/static/js/mapbox'),
    tomselect: path.resolve(
      __dirname,
      '../connect_labs/static/js/tomselect.js',
    ),
    'chat-widget': path.resolve(
      __dirname,
      '../connect_labs/static/js/chat-widget.tsx',
    ),
    'workflow-runner': path.resolve(
      __dirname,
      '../connect_labs/static/js/workflow-runner.tsx',
    ),
    // The sandboxed page frame (workflow/sandbox.py): runs a page's render code in an
    // opaque-origin iframe; the runner above draws it in host mode.
    'workflow-sandbox': path.resolve(
      __dirname,
      '../connect_labs/static/js/workflow-sandbox.tsx',
    ),
    // A data space's artifacts on the Data page (labsdata): the same sandbox host, for the
    // page's own script to mount (components/workflow/sandbox/artifact.tsx).
    'space-artifact': path.resolve(
      __dirname,
      '../connect_labs/static/js/space-artifact.tsx',
    ),
    // The page behind a public link to a saved run: the same sandbox host, with the frame
    // drawing only the copy (components/workflow/sandbox/publicRun.tsx).
    'public-run': path.resolve(
      __dirname,
      '../connect_labs/static/js/public-run.tsx',
    ),
    'pipeline-editor': path.resolve(
      __dirname,
      '../connect_labs/static/js/pipeline-editor.tsx',
    ),
    'task-progress': path.resolve(
      __dirname,
      '../connect_labs/static/js/task-progress.ts',
    ),
    'solicitation-chat': path.resolve(
      __dirname,
      '../connect_labs/static/js/solicitation-chat.tsx',
    ),
    // Connect Web's form player and post-submission progress poller (connect_labs/connect_web).
    'connect-web': path.resolve(
      __dirname,
      '../connect_labs/static/js/connect-web.tsx',
    ),
    // Connect Web's Inbox (PersonalID messages and notifications), and the top bar's unread badge
    // (every Connect Web page; no React).
    'connect-web-inbox': path.resolve(
      __dirname,
      '../connect_labs/static/js/connect-web-inbox.tsx',
    ),
    'connect-web-badge': path.resolve(
      __dirname,
      '../connect_labs/static/js/connect-web-badge.ts',
    ),
    // Sprouts: a fully custom UI on Connect Web over its headless API (connect_web/headless.py).
    'connect-web-sprouts': path.resolve(
      __dirname,
      '../connect_labs/static/js/connect-web-sprouts.tsx',
    ),
  },
  output: {
    path: path.resolve(__dirname, '../connect_labs/static/bundles/'),
    publicPath: '/static/bundles/',
    filename: 'js/[name]-bundle.js',
    chunkFilename: 'js/[name]-bundle.js',
  },
  plugins: [
    new BundleTracker({
      path: path.resolve(path.join(__dirname, '../')),
      filename: 'webpack-stats.json',
    }),
    new MiniCssExtractPlugin({ filename: 'css/[name].css' }),
    new Dotenv({ path: './.env' }),
  ],
  module: {
    rules: [
      {
        test: /\.(js|jsx|ts|tsx)$/,
        exclude: /node_modules/,
        loader: 'babel-loader',
      },
      {
        test: /\.css$/i,
        use: [
          MiniCssExtractPlugin.loader,
          {
            loader: 'css-loader',
            options: {
              sourceMap: false, // Strip source map references to avoid WhiteNoise errors with tomselect.js
            },
          },
          {
            loader: 'postcss-loader',
            options: {
              postcssOptions: {
                plugins: [
                  require('@tailwindcss/postcss'),
                  require('autoprefixer'),
                  require('./postcss-host-viewport'),
                ],
              },
            },
          },
        ],
      },
      {
        test: /\.(scss|sass)$/i,
        use: [
          MiniCssExtractPlugin.loader,
          'css-loader',
          {
            loader: 'postcss-loader',
            options: {
              postcssOptions: {
                plugins: [
                  require('@tailwindcss/postcss'),
                  require('autoprefixer'),
                  require('./postcss-host-viewport'),
                ],
              },
            },
          },
          'sass-loader',
        ],
      },
    ],
  },
  resolve: {
    modules: ['node_modules'],
    extensions: ['.js', '.jsx', '.ts', '.tsx'],
    alias: {
      '@': path.resolve(__dirname, '../'),
    },
  },
  devtool: 'eval-cheap-source-map',
};
