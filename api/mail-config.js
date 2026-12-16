module.exports = function handler(req, res) {
  res.setHeader('Cache-Control', 'no-store');
  res.json({clientId: process.env.MICROSOFT_CLIENT_ID || ''});
};
